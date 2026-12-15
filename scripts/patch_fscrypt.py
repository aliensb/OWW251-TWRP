#!/usr/bin/env python3
"""Patch TWRP android-11 fscrypt v2 + partition.cpp for OWW251 (Keymaster 4.1 wrappedkey_v0).

1. FsCrypt.cpp (per_boot_key):
   In recovery mode we only unwrap existing DE/CE keys; skip generating ephemeral
   per_boot_key so QTI Keymaster 4.1 TA never gets generateKey(-49).

2. partition.cpp (Setup_Data_Media):
   Do NOT unmount /data right after Decrypt_FBE_DE() when Is_FBE is true.
   On Android 11 / fscrypt v2 (FS_IOC_ADD_ENCRYPTION_KEY), fscrypt keys live inside
   the mounted /data superblock; unmounting /data in Setup_Data_Media() evicts the
   DE key before Decrypt_Device("!") tries to read /data/misc/vold/user_keys/ce/0.
   Because /data stays mounted (so later Mount() returns early) and Post_Decrypt()
   skips Bind_Mount() on /dev/block/mmcblk* devices, explicitly call Bind_Mount(false)
   here so /sdcard is bind-mounted to /data/media/0.

3. FsCrypt.cpp (fscrypt_unlock_user_key):
   Belt-and-suspenders guard: if /data was remounted and DE keys were evicted from
   the superblock keyring (so user_key_dir/ce is unreadable), re-install systemwide
   and user DE keys before reading user CE key.
"""
from pathlib import Path

# 1 & 3: FsCrypt.cpp
fc_path = Path("twrp/bootable/recovery/crypto/fscrypt/FsCrypt.cpp")
fc = fc_path.read_text(encoding="utf-8")

old_fc = """    KeyBuffer per_boot_key;
    if (!generateStorageKey(makeGen(options), &per_boot_key)) return false;
    EncryptionPolicy per_boot_policy;
    if (!install_storage_key(DATA_MNT_POINT, options, per_boot_key, &per_boot_policy)) return false;
    std::string per_boot_ref_filename = std::string("/data") + fscrypt_key_per_boot_ref;
    if (!::writeStringToFile(per_boot_policy.key_raw_ref, per_boot_ref_filename))
        return false;
    LOG(INFO) << "Wrote per boot key reference to:" << per_boot_ref_filename;"""

new_fc = """    // Recovery only needs to unwrap existing DE/CE keys; skip generating
    // ephemeral per_boot_key so QTI Keymaster 4.1 TA never gets generateKey(-49).
    LOG(INFO) << "Skipping ephemeral per_boot_key generation in recovery";"""

if old_fc not in fc:
    raise SystemExit("ERROR: Expected per_boot_key block not found in FsCrypt.cpp!")
fc = fc.replace(old_fc, new_fc, 1)

old_unlock = """        auto auth = authentication_from_hex(token_hex, secret_hex);
        if (!auth) return false;
        if (!read_and_install_user_ce_key(user_id, *auth)) {"""

new_unlock = """        if (!::pathExists(user_key_dir + "/ce")) {
            LOG(INFO) << "DE keys evicted after /data remount, re-installing DE keys";
            fscrypt_initialize_systemwide_keys();
            load_all_de_keys();
        }
        auto auth = authentication_from_hex(token_hex, secret_hex);
        if (!auth) return false;
        if (!read_and_install_user_ce_key(user_id, *auth)) {"""

if old_unlock not in fc:
    raise SystemExit("ERROR: Expected fscrypt_unlock_user_key block not found in FsCrypt.cpp!")
fc = fc.replace(old_unlock, new_unlock, 1)

fc_path.write_text(fc, encoding="utf-8")
print("Patched FsCrypt.cpp successfully")

# 2: partition.cpp (preserve /data mount for fscrypt v2 superblock keyring)
part_path = Path("twrp/bootable/recovery/partition.cpp")
part = part_path.read_text(encoding="utf-8")

old_part = """\t\t\tStorage_Path = Mount_Point + "/media/0";
\t\t\tSymlink_Path = Storage_Path;
\t\t\tDataManager::SetValue(TW_INTERNAL_PATH, Mount_Point + "/media/0");
\t\t\tUnMount(true);"""

new_part = """\t\t\tStorage_Path = Mount_Point + "/media/0";
\t\t\tSymlink_Path = Storage_Path;
\t\t\tDataManager::SetValue(TW_INTERNAL_PATH, Mount_Point + "/media/0");
\t\t\tif (!Is_FBE)
\t\t\t\tUnMount(true);
\t\t\telse if (!Symlink_Mount_Point.empty())
\t\t\t\tBind_Mount(false);"""

if old_part not in part:
    raise SystemExit("ERROR: Expected Setup_Data_Media UnMount block not found in partition.cpp!")

part_path.write_text(part.replace(old_part, new_part, 1), encoding="utf-8")
print("Patched partition.cpp successfully")
