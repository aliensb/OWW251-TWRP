#!/usr/bin/env python3
"""Export repack base bundle after full TWRP build and perform fast recovery.img repacking.

Subcommands:
  export  - Save base ramdisk + AOSP mkbootimg/avbtool/key + metadata after `m recoveryimage`.
  repack  - Unpack cached base ramdisk, overlay current recovery/root & device.mk prebuilts,
            repack cpio/gzip, rebuild boot image (header v2 + dtb + recovery_dtbo), and
            re-sign with AVB hash footer.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

TEXT_LF_SUFFIXES = (".sh", ".rc", ".fstab", ".xml", ".prop")


def strip_make_comment(line: str) -> str:
    """Remove trailing `# ...` comments outside quotes."""
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def join_make_lines(text: str) -> list[str]:
    """Join Make backslash line continuations."""
    logical: list[str] = []
    buf = ""
    for raw in text.splitlines():
        cleaned = strip_make_comment(raw)
        if not cleaned and not buf:
            continue
        if cleaned.endswith("\\"):
            buf += cleaned[:-1].rstrip() + " "
        else:
            buf += cleaned
            if buf.strip():
                logical.append(buf.strip())
            buf = ""
    if buf.strip():
        logical.append(buf.strip())
    return logical


def expand_vars(val: str, env: dict[str, str]) -> str:
    """Expand $(VAR) references using env."""
    pattern = re.compile(r"\$\(([A-Za-z0-9_]+)\)")
    for _ in range(8):
        new_val = pattern.sub(lambda m: env.get(m.group(1), m.group(0)), val)
        if new_val == val:
            break
        val = new_val
    return val


def parse_makefile_vars(path: Path, initial_env: dict[str, str] | None = None) -> dict[str, str]:
    """Parse simple Make variable assignments (:=, =, +=) from a .mk file."""
    env: dict[str, str] = dict(initial_env or {})
    assign_re = re.compile(r"^([A-Za-z0-9_]+)\s*(\+:=|:=|\+=|=)\s*(.*)$")
    for line in join_make_lines(path.read_text(encoding="utf-8")):
        m = assign_re.match(line)
        if not m:
            continue
        name, op, rhs = m.group(1), m.group(2), m.group(3).strip()
        rhs_exp = expand_vars(rhs, env)
        if op == "+=":
            prev = env.get(name, "")
            env[name] = (prev + " " + rhs_exp).strip() if prev else rhs_exp
        else:
            env[name] = rhs_exp
    # Final pass to resolve any late-bound `=` references
    for k in list(env.keys()):
        env[k] = expand_vars(env[k], env)
    return env


def strip_device_prefix(path_str: str, device_path: str) -> str:
    prefix = device_path.rstrip("/") + "/"
    if path_str.startswith(prefix):
        return path_str[len(prefix) :]
    return path_str


def parse_board_config(repo_dir: Path) -> dict:
    """Extract boot image & AVB parameters from BoardConfig.mk."""
    bc_path = repo_dir / "BoardConfig.mk"
    v = parse_makefile_vars(bc_path)
    device_path = v.get("DEVICE_PATH", "device/oppo/OWW251")

    mkbootimg_args = shlex.split(v.get("BOARD_MKBOOTIMG_ARGS", ""))
    os_version = ""
    os_patch_level = ""
    for i, tok in enumerate(mkbootimg_args):
        if tok == "--os_version" and i + 1 < len(mkbootimg_args):
            os_version = mkbootimg_args[i + 1]
        elif tok == "--os_patch_level" and i + 1 < len(mkbootimg_args):
            os_patch_level = mkbootimg_args[i + 1]

    cfg = {
        "device_path": device_path,
        "header_version": v["BOARD_BOOTIMG_HEADER_VERSION"],
        "kernel_base": v["BOARD_KERNEL_BASE"],
        "kernel_offset": v["BOARD_KERNEL_OFFSET"],
        "ramdisk_offset": v["BOARD_RAMDISK_OFFSET"],
        "tags_offset": v["BOARD_KERNEL_TAGS_OFFSET"],
        "dtb_offset": v["BOARD_DTB_OFFSET"],
        "pagesize": v["BOARD_KERNEL_PAGESIZE"],
        "cmdline": v["BOARD_KERNEL_CMDLINE"],
        "kernel_rel": strip_device_prefix(v["TARGET_PREBUILT_KERNEL"], device_path),
        "dtb_rel": strip_device_prefix(v["TARGET_PREBUILT_DTB"], device_path),
        "dtbo_rel": strip_device_prefix(v.get("BOARD_PREBUILT_DTBOIMAGE", ""), device_path),
        "include_recovery_dtbo": v.get("BOARD_INCLUDE_RECOVERY_DTBO", "").lower() == "true",
        "os_version": os_version,
        "os_patch_level": os_patch_level,
        "partition_size": int(v["BOARD_RECOVERYIMAGE_PARTITION_SIZE"], 0),
        "avb_enable": v.get("BOARD_AVB_ENABLE", "").lower() == "true",
        "avb_key_path": v.get("BOARD_AVB_RECOVERY_KEY_PATH", ""),
        "avb_algorithm": v.get("BOARD_AVB_RECOVERY_ALGORITHM", "SHA256_RSA4096"),
        "avb_rollback_index": v.get("BOARD_AVB_RECOVERY_ROLLBACK_INDEX", "0"),
        "platform_security_patch": v.get("PLATFORM_SECURITY_PATCH", ""),
    }
    return cfg


def parse_device_copy_files(repo_dir: Path, device_path: str) -> list[tuple[str, str]]:
    """Extract PRODUCT_COPY_FILES mappings targeting recovery/root from device.mk."""
    dev_mk = repo_dir / "device.mk"
    v = parse_makefile_vars(
        dev_mk,
        initial_env={
            "TARGET_COPY_OUT_RECOVERY": "recovery",
            "DEVICE_PATH": device_path,
        },
    )
    raw_entries = v.get("PRODUCT_COPY_FILES", "").split()
    pairs: list[tuple[str, str]] = []
    for entry in raw_entries:
        if ":" not in entry:
            continue
        src, dst = entry.split(":", 1)
        if not dst.startswith("recovery/root/"):
            continue
        src_rel = strip_device_prefix(src, device_path)
        dst_rel = dst[len("recovery/root/") :]
        pairs.append((src_rel, dst_rel))
    return pairs


def collect_recovery_root_files(repo_dir: Path) -> list[str]:
    """Return sorted ramdisk-relative paths of all files/symlinks in recovery/root."""
    root_dir = repo_dir / "recovery" / "root"
    if not root_dir.is_dir():
        return []
    result: list[str] = []
    for p in root_dir.rglob("*"):
        if p.is_file() or p.is_symlink():
            result.append(p.relative_to(root_dir).as_posix())
    return sorted(result)


def detect_compression(path: Path) -> str:
    magic = path.read_bytes()[:4]
    if magic[:2] == b"\x1f\x8b":
        return "gzip"
    if magic == b"\x04\x22\x4d\x18":
        return "lz4"
    if magic == b"\x02\x21\x4c\x18":
        return "lz4-legacy"
    raise SystemExit(f"ERROR: Unsupported ramdisk compression magic: {magic.hex()}")


def run_cmd(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    print(f"+ {' '.join(shlex.quote(c) for c in cmd)}", flush=True)
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=check)


def target_file_mode(ramdisk_rel: str) -> int:
    """Return AOSP-compatible file mode for overlaid recovery ramdisk files."""
    if (
        ramdisk_rel.startswith(("system/bin/", "sbin/", "vendor/bin/"))
        or ramdisk_rel.endswith(".sh")
    ):
        return 0o755
    if "/" not in ramdisk_rel and ramdisk_rel.startswith("init") and ramdisk_rel.endswith(".rc"):
        return 0o750
    return 0o644


def copy_with_normalization(src: Path, dst: Path, ramdisk_rel: str) -> None:
    """Copy a file or symlink into unpacked ramdisk with proper mode and LF endings."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    if src.is_symlink():
        os.symlink(os.readlink(src), dst)
        return

    data = src.read_bytes()
    if ramdisk_rel.endswith(TEXT_LF_SUFFIXES):
        data = data.replace(b"\r\n", b"\n")
    dst.write_bytes(data)
    os.chmod(dst, target_file_mode(ramdisk_rel))


def copy_host_binary_with_libs(twrp_dir: Path, out_dir: Path, tool_name: str) -> Path | None:
    """Copy an AOSP host binary and its host-local shared libraries into out_dir/host/."""
    host_root = (twrp_dir / "out" / "host" / "linux-x86").resolve()
    host_bin = host_root / "bin" / tool_name
    if not host_bin.is_file():
        return None

    dst_bin = out_dir / "host" / "bin" / tool_name
    dst_bin.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(host_bin, dst_bin)
    os.chmod(dst_bin, 0o755)

    # Copy any shared libraries resolved inside out/host/linux-x86 (e.g. $ORIGIN/../lib64/*.so)
    ldd = subprocess.run(["ldd", str(host_bin)], capture_output=True, text=True)
    copied_libs: list[str] = []
    if ldd.returncode == 0:
        for line in ldd.stdout.splitlines():
            if "=>" not in line:
                continue
            left, right = line.split("=>", 1)
            soname = left.strip()
            path_part = right.strip().split(" ", 1)[0]
            if not path_part or path_part == "not":
                continue
            try:
                resolved = Path(path_part).resolve()
                rel = resolved.relative_to(host_root)
            except ValueError:
                continue
            dst_lib = out_dir / "host" / rel.parent / soname
            dst_lib.parent.mkdir(parents=True, exist_ok=True)
            if not dst_lib.exists():
                shutil.copy2(resolved, dst_lib)
                copied_libs.append(str(rel.parent / soname))
    if copied_libs:
        print(f"Copied {len(copied_libs)} host lib(s) for {tool_name}: {', '.join(sorted(copied_libs))}")
    return dst_bin


def export_tool_mkbootimg(twrp_dir: Path, out_dir: Path) -> list[str]:
    """Export mkbootimg, preferring AOSP's built host binary (exact py2/py3 runtime)."""
    dst_bin = copy_host_binary_with_libs(twrp_dir, out_dir, "mkbootimg")
    if dst_bin is not None:
        res = subprocess.run([str(dst_bin), "--help"], capture_output=True, text=True)
        if res.returncode == 0:
            print("Exported host mkbootimg binary")
            return ["host/bin/mkbootimg"]
        print(f"WARNING: host mkbootimg failed verification (rc={res.returncode}): {res.stderr.strip()}")

    src_dir = twrp_dir / "system" / "tools" / "mkbootimg"
    dst_dir = out_dir / "mkbootimg"
    dst_dir.mkdir(parents=True, exist_ok=True)

    py_entry = src_dir / "mkbootimg.py"
    if py_entry.is_file():
        for py_file in src_dir.glob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            # AOSP 11 mkbootimg.py uses Python 2 integer division `/` in get_number_of_pages()
            if py_file.name == "mkbootimg.py":
                content = content.replace(
                    "(image_size + page_size - 1) / page_size",
                    "(image_size + page_size - 1) // page_size",
                )
            (dst_dir / py_file.name).write_text(content, encoding="utf-8")
        cmd = ["python3", str(dst_dir / "mkbootimg.py"), "--help"]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            print("Exported standalone mkbootimg.py (python3)")
            return ["python3", "mkbootimg/mkbootimg.py"]
        print(f"WARNING: mkbootimg.py failed verification (rc={res.returncode}): {res.stderr.strip()}")

    raise SystemExit("ERROR: Failed to export a working mkbootimg from TWRP tree")


def export_tool_avbtool(twrp_dir: Path, out_dir: Path) -> list[str]:
    """Export avbtool, preferring AOSP's built host binary (AOSP 11 avbtool is py2 embedded)."""
    dst_bin = copy_host_binary_with_libs(twrp_dir, out_dir, "avbtool")
    if dst_bin is not None:
        res = subprocess.run([str(dst_bin), "version"], capture_output=True, text=True)
        if res.returncode == 0:
            print(f"Exported host avbtool: {res.stdout.strip()}")
            return ["host/bin/avbtool"]
        print(f"WARNING: host avbtool failed verification (rc={res.returncode}): {res.stderr.strip()}")

    candidates = [
        twrp_dir / "external" / "avb" / "avbtool.py",
        twrp_dir / "external" / "avb" / "avbtool",
    ]
    for cand in candidates:
        if cand.is_file():
            dst = out_dir / "avbtool.py"
            shutil.copy2(cand, dst)
            os.chmod(dst, 0o755)
            res = subprocess.run(["python3", str(dst), "version"], capture_output=True, text=True)
            if res.returncode == 0:
                print(f"Exported avbtool.py: {res.stdout.strip()}")
                return ["python3", "avbtool.py"]
            print(f"WARNING: {cand.name} under python3 failed (rc={res.returncode}): {res.stderr.strip()}")

    raise SystemExit("ERROR: Failed to export a working avbtool from TWRP tree")


def resolve_tool_cmd(base_dir: Path, spec: list[str]) -> list[str]:
    if spec[0] == "python3":
        return ["python3", str(base_dir / spec[1])]
    return [str(base_dir / spec[0])]


def cmd_export(args: argparse.Namespace) -> None:
    twrp_dir = Path(args.twrp_dir).resolve()
    repo_dir = Path(args.repo_dir).resolve()
    out_dir = Path(args.out_dir).resolve()

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    product_out = twrp_dir / "out" / "target" / "product" / "OWW251"
    ramdisk_src = product_out / "ramdisk-recovery.img"
    if not ramdisk_src.is_file():
        raise SystemExit(f"ERROR: Base ramdisk not found: {ramdisk_src}")

    ramdisk_dst = out_dir / "ramdisk-recovery.img"
    shutil.copy2(ramdisk_src, ramdisk_dst)
    compression = detect_compression(ramdisk_dst)

    boot_cfg = parse_board_config(repo_dir)
    mkbootimg_cmd = export_tool_mkbootimg(twrp_dir, out_dir)
    avbtool_cmd = export_tool_avbtool(twrp_dir, out_dir)

    avb_key_rel = ""
    if boot_cfg["avb_enable"] and boot_cfg["avb_key_path"]:
        key_src = twrp_dir / boot_cfg["avb_key_path"]
        if not key_src.is_file():
            raise SystemExit(f"ERROR: AVB signing key not found: {key_src}")
        key_dst = out_dir / "avb_recovery_key.pem"
        shutil.copy2(key_src, key_dst)
        avb_key_rel = key_dst.name

    recovery_root_files = collect_recovery_root_files(repo_dir)
    copy_pairs = parse_device_copy_files(repo_dir, boot_cfg["device_path"])

    manifest = {
        "version": 1,
        "ramdisk_compression": compression,
        "mkbootimg_cmd": mkbootimg_cmd,
        "avbtool_cmd": avbtool_cmd,
        "avb_key_rel": avb_key_rel,
        "boot_config": boot_cfg,
        "recovery_root_files": recovery_root_files,
        "device_copy_targets": sorted(dst for _, dst in copy_pairs),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    recovery_img = product_out / "recovery.img"
    if recovery_img.is_file():
        print("=== Full build recovery.img AVB info ===")
        run_cmd(resolve_tool_cmd(out_dir, avbtool_cmd) + ["info_image", "--image", str(recovery_img)], check=False)

    total_bytes = sum(p.stat().st_size for p in out_dir.rglob("*") if p.is_file())
    print(
        f"Exported repack base bundle to {out_dir} "
        f"({total_bytes / (1024 * 1024):.2f} MiB, compression={compression}, "
        f"recovery_root_files={len(recovery_root_files)}, prebuilt_copies={len(copy_pairs)})"
    )


def unpack_ramdisk(ramdisk_img: Path, compression: str, dest_dir: Path) -> None:
    if compression == "gzip":
        decomp_cmd = ["gzip", "-dc", str(ramdisk_img)]
    elif compression in ("lz4", "lz4-legacy"):
        decomp_cmd = ["lz4", "-dc", str(ramdisk_img)]
    else:
        raise SystemExit(f"ERROR: Unsupported compression: {compression}")

    decomp = subprocess.Popen(decomp_cmd, stdout=subprocess.PIPE)
    assert decomp.stdout is not None
    cpio = subprocess.Popen(
        ["cpio", "-idmu", "--no-absolute-filenames"],
        stdin=decomp.stdout,
        cwd=str(dest_dir),
    )
    decomp.stdout.close()
    cpio_rc = cpio.wait()
    decomp_rc = decomp.wait()
    if decomp_rc != 0 or cpio_rc != 0:
        raise SystemExit(f"ERROR: Failed to unpack ramdisk (decomp={decomp_rc}, cpio={cpio_rc})")


def pack_ramdisk(src_dir: Path, compression: str, out_ramdisk: Path) -> None:
    # Collect sorted relative paths without leading "./" and excluding "."
    entries: list[str] = []
    for root, dirs, files in os.walk(src_dir, followlinks=False):
        rel_root = Path(root).relative_to(src_dir)
        dirs.sort()
        files.sort()
        for name in dirs + files:
            rel = (rel_root / name).as_posix() if str(rel_root) != "." else name
            entries.append(rel)
    entries.sort()
    filelist_bytes = ("\n".join(entries) + "\n").encode("utf-8")

    if compression == "gzip":
        comp_cmd = ["gzip", "-9n"]
    elif compression == "lz4-legacy":
        comp_cmd = ["lz4", "-l", "-9", "-c"]
    elif compression == "lz4":
        comp_cmd = ["lz4", "-9", "-c"]
    else:
        raise SystemExit(f"ERROR: Unsupported compression: {compression}")

    with out_ramdisk.open("wb") as out_f:
        cpio = subprocess.Popen(
            ["cpio", "-o", "-H", "newc", "--owner=+0:+0", "--quiet"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=str(src_dir),
        )
        assert cpio.stdin is not None and cpio.stdout is not None
        comp = subprocess.Popen(comp_cmd, stdin=cpio.stdout, stdout=out_f)
        cpio.stdout.close()
        cpio.stdin.write(filelist_bytes)
        cpio.stdin.close()
        comp_rc = comp.wait()
        cpio_rc = cpio.wait()

    if cpio_rc != 0 or comp_rc != 0:
        raise SystemExit(f"ERROR: Failed to pack ramdisk (cpio={cpio_rc}, comp={comp_rc})")


def print_ramdisk_diagnostics(rootfs: Path) -> None:
    print("=== 诊断: repacked recovery root 关键文件 ===")
    run_cmd(["du", "-sh", str(rootfs)], check=False)
    check_paths = [
        "system/bin/twrp",
        "system/bin/prepdecrypt.sh",
        "system/bin/recovery_watchdog.sh",
        "system/bin/rebootedl.sh",
        "system/bin/qseecomd",
        "system/bin/android.hardware.keymaster@4.1-service-qti",
        "system/bin/android.hardware.gatekeeper@1.0-service-qti",
        "system/bin/hwservicemanager",
        "system/etc/vintf/manifest.xml",
        "vendor/etc/vintf/manifest.xml",
        "vendor_lib/libion.so",
    ]
    for rel in check_paths:
        p = rootfs / rel
        if p.exists() or p.is_symlink():
            st = p.lstat()
            mode = stat.filemode(st.st_mode)
            print(f"  {mode} {st.st_size:>10d}  {rel}")
        else:
            print(f"  MISSING               {rel}")


def cmd_repack(args: argparse.Namespace) -> None:
    os.umask(0o022)
    base_dir = Path(args.base_dir).resolve()
    repo_dir = Path(args.repo_dir).resolve()
    output_img = Path(args.output).resolve()
    output_img.parent.mkdir(parents=True, exist_ok=True)

    manifest_path = base_dir / "manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"ERROR: Repack base manifest not found: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    ramdisk_base = base_dir / "ramdisk-recovery.img"
    compression = manifest["ramdisk_compression"]
    boot_cfg = manifest["boot_config"]

    current_root_files = collect_recovery_root_files(repo_dir)
    prev_root_files = set(manifest.get("recovery_root_files", []))
    removed_files = sorted(prev_root_files - set(current_root_files))

    copy_pairs = parse_device_copy_files(repo_dir, boot_cfg["device_path"])

    with tempfile.TemporaryDirectory(prefix="twrp_repack_") as tmp:
        tmp_path = Path(tmp)
        rootfs = tmp_path / "root"
        rootfs.mkdir(mode=0o755)

        print(f"Unpacking base ramdisk ({compression})...")
        unpack_ramdisk(ramdisk_base, compression, rootfs)

        # Remove files that were deleted from recovery/root since base build
        for rel in removed_files:
            if rel.startswith(("system/lib/", "system/etc/vintf/")):
                print(
                    f"WARNING: Removed '{rel}' previously existed in recovery/root and may have "
                    f"shadowed a base TWRP file. Consider running a full build if needed.",
                    flush=True,
                )
            stale = rootfs / rel
            if stale.exists() or stale.is_symlink():
                print(f"Removing deleted recovery/root file from ramdisk: {rel}")
                stale.unlink()

        # Overlay recovery/root/**
        src_root = repo_dir / "recovery" / "root"
        for rel in current_root_files:
            copy_with_normalization(src_root / rel, rootfs / rel, rel)
        print(f"Overlaid {len(current_root_files)} file(s) from recovery/root/")

        # Keep etc/recovery.fstab synced if etc is not a symlink to system/etc
        etc_dir = rootfs / "etc"
        etc_fstab = etc_dir / "recovery.fstab"
        sys_fstab = src_root / "system" / "etc" / "recovery.fstab"
        if sys_fstab.is_file() and not etc_dir.is_symlink() and etc_fstab.is_file() and not etc_fstab.is_symlink():
            copy_with_normalization(sys_fstab, etc_fstab, "etc/recovery.fstab")

        # Overlay device.mk PRODUCT_COPY_FILES (prebuilt HAL binaries & vendor libs)
        for src_rel, dst_rel in copy_pairs:
            src_file = repo_dir / src_rel
            if not src_file.is_file():
                raise SystemExit(f"ERROR: Missing prebuilt file referenced in device.mk: {src_file}")
            copy_with_normalization(src_file, rootfs / dst_rel, dst_rel)
        print(f"Overlaid {len(copy_pairs)} prebuilt file(s) from device.mk")

        print_ramdisk_diagnostics(rootfs)

        new_ramdisk = tmp_path / "ramdisk-recovery-new.img"
        print(f"Repacking ramdisk ({compression})...")
        pack_ramdisk(rootfs, compression, new_ramdisk)
        print(
            f"Ramdisk size: base={ramdisk_base.stat().st_size} bytes -> "
            f"new={new_ramdisk.stat().st_size} bytes"
        )

        # Build boot image with mkbootimg
        kernel_img = repo_dir / boot_cfg["kernel_rel"]
        dtb_img = repo_dir / boot_cfg["dtb_rel"]
        for label, p in (("kernel", kernel_img), ("dtb", dtb_img)):
            if not p.is_file():
                raise SystemExit(f"ERROR: Missing {label} image: {p}")

        mkboot_cmd = resolve_tool_cmd(base_dir, manifest["mkbootimg_cmd"]) + [
            "--kernel", str(kernel_img),
            "--ramdisk", str(new_ramdisk),
            "--cmdline", boot_cfg["cmdline"],
            "--base", boot_cfg["kernel_base"],
            "--pagesize", boot_cfg["pagesize"],
            "--header_version", boot_cfg["header_version"],
            "--kernel_offset", boot_cfg["kernel_offset"],
            "--ramdisk_offset", boot_cfg["ramdisk_offset"],
            "--tags_offset", boot_cfg["tags_offset"],
            "--dtb_offset", boot_cfg["dtb_offset"],
            "--dtb", str(dtb_img),
            "--output", str(output_img),
        ]
        if boot_cfg["include_recovery_dtbo"] and boot_cfg["dtbo_rel"]:
            dtbo_img = repo_dir / boot_cfg["dtbo_rel"]
            if not dtbo_img.is_file():
                raise SystemExit(f"ERROR: Missing recovery_dtbo image: {dtbo_img}")
            mkboot_cmd += ["--recovery_dtbo", str(dtbo_img)]
        if boot_cfg["os_version"]:
            mkboot_cmd += ["--os_version", boot_cfg["os_version"]]
        if boot_cfg["os_patch_level"]:
            mkboot_cmd += ["--os_patch_level", boot_cfg["os_patch_level"]]

        run_cmd(mkboot_cmd)

        raw_size = output_img.stat().st_size
        part_size = int(boot_cfg["partition_size"])
        print(f"Raw boot image size: {raw_size} / {part_size} bytes")
        if raw_size >= part_size:
            raise SystemExit(
                f"ERROR: Repacked recovery.img ({raw_size} bytes) exceeds partition size ({part_size} bytes)"
            )

        # Add AVB hash footer matching BoardConfig.mk
        if boot_cfg["avb_enable"]:
            avb_cmd = resolve_tool_cmd(base_dir, manifest["avbtool_cmd"]) + [
                "add_hash_footer",
                "--image", str(output_img),
                "--partition_size", str(part_size),
                "--partition_name", "recovery",
            ]
            if manifest.get("avb_key_rel"):
                avb_cmd += [
                    "--key", str(base_dir / manifest["avb_key_rel"]),
                    "--algorithm", boot_cfg["avb_algorithm"],
                ]
            if boot_cfg.get("avb_rollback_index") is not None:
                avb_cmd += ["--rollback_index", str(boot_cfg["avb_rollback_index"])]
            if boot_cfg.get("os_version"):
                avb_cmd += [
                    "--prop",
                    f"com.android.build.recovery.os_version:{boot_cfg['os_version'].split('.')[0]}",
                ]
            if boot_cfg.get("platform_security_patch"):
                avb_cmd += [
                    "--prop",
                    f"com.android.build.recovery.security_patch:{boot_cfg['platform_security_patch']}",
                ]
            run_cmd(avb_cmd)

            print("=== Repacked recovery.img AVB info ===")
            run_cmd(
                resolve_tool_cmd(base_dir, manifest["avbtool_cmd"])
                + ["info_image", "--image", str(output_img)]
            )

    # Ensure non-root CI steps (upload-artifact) can read the output image cleanly
    os.chmod(output_img, 0o644)
    sudo_uid = os.environ.get("SUDO_UID")
    sudo_gid = os.environ.get("SUDO_GID")
    if sudo_uid and sudo_gid:
        os.chown(output_img, int(sudo_uid), int(sudo_gid))
        os.chown(output_img.parent, int(sudo_uid), int(sudo_gid))

    print(f"Successfully repacked {output_img} ({output_img.stat().st_size} bytes)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Export TWRP repack base or fast-repack recovery.img")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="Export repack base bundle after full build")
    p_exp.add_argument("--twrp-dir", required=True)
    p_exp.add_argument("--repo-dir", required=True)
    p_exp.add_argument("--out-dir", required=True)
    p_exp.set_defaults(func=cmd_export)

    p_rep = sub.add_parser("repack", help="Fast-repack recovery.img from cached base bundle")
    p_rep.add_argument("--base-dir", required=True)
    p_rep.add_argument("--repo-dir", required=True)
    p_rep.add_argument("--output", required=True)
    p_rep.set_defaults(func=cmd_repack)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
