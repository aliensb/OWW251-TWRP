#!/system/bin/sh
#
# OPPO Watch X2 (OWW251) - FBE v2 解密前准备脚本
# 1. 等待动态分区 /dev/block/mapper/{vendor,system} 就绪
# 2. 临时只读挂载 /vendor 到 /v：
#    - 读取 ro.vendor.build.security_patch 并通过 resetprop 同步
#    - 补齐 ramdisk 中缺失的 vendor 运行期 .so 依赖（如 libdiag.so / libxml2.so /
#      vendor.qti.hardware.powerstateservice@1.0.so / hw/gatekeeper*.so / librpmb.so 等）
#      到内存盘 /vendor/lib，随后立即卸载 /v，避免占用 /vendor 分区
# 3. 临时只读挂载 /system 到 /s：
#    - 读取 ro.build.version.release 与 ro.build.version.security_patch 并同步
#    - 如有系统/VNDK 缺失库（如 libxml2.so）一并兜底补齐，随后卸载 /s
# 4. 只读挂载 modem -> /vendor/firmware_mnt、persist -> /mnt/vendor/persist（供 TZ/Keymaster/drmfs）
# 5. 设置 crypto.ready=1 拉起 qseecomd -> keymaster-4-1-qti / gatekeeper-1-0-qti

LOGFILE=/tmp/prepdecrypt.log
TWLOG=/tmp/recovery.log

log() {
    echo "I:prepdecrypt::$*" >> "$LOGFILE"
    echo "I:prepdecrypt::$*" >> "$TWLOG"
}

if [ -x /system/bin/resetprop ]; then
    SETPROP=/system/bin/resetprop
elif [ -x /sbin/resetprop ]; then
    SETPROP=/sbin/resetprop
else
    SETPROP=setprop
fi

log "Starting OWW251 prepdecrypt (SETPROP=$SETPROP)"

# 1. 等待动态分区 dm 设备出现（最多 8 秒）
i=0
while [ ! -e /dev/block/mapper/vendor ] && [ "$i" -lt 8 ]; do
    if [ "$i" -eq 2 ] && [ -x /system/bin/lptools ]; then
        log "mapper/vendor not ready yet, trying lptools map"
        /system/bin/lptools map vendor >/dev/null 2>&1 || true
        /system/bin/lptools map system >/dev/null 2>&1 || true
    fi
    sleep 1
    i=$((i + 1))
done

copy_if_missing() {
    src="$1"
    dst="$2"
    name=$(basename "$src")
    if [ -e "$src" ] && [ ! -e "$dst/$name" ] && [ ! -e "/system/lib/$name" ]; then
        cp -L "$src" "$dst/$name" 2>/dev/null && chmod 0644 "$dst/$name" 2>/dev/null && log "Copied $name -> $dst/"
    fi
}

resolve_deps_from_dir() {
    search_dir="$1"
    [ -d "$search_dir" ] || return 0
    for pass in 1 2 3; do
        added=0
        for bin in \
            /system/bin/qseecomd \
            /system/bin/vendor.qti.hardware.qseecom@1.0-service \
            /system/bin/android.hardware.keymaster@4.1-service-qti \
            /system/bin/android.hardware.gatekeeper@1.0-service-qti \
            /vendor/lib/*.so \
            /vendor/lib/hw/*.so
        do
            [ -f "$bin" ] || continue
            deps=$(grep -aoE '[A-Za-z0-9._@+-]+\.so' "$bin" 2>/dev/null | sort -u)
            for dep in $deps; do
                if [ ! -e "/system/lib/$dep" ] && [ ! -e "/vendor/lib/$dep" ] && [ -e "$search_dir/$dep" ]; then
                    cp -L "$search_dir/$dep" "/vendor/lib/$dep" 2>/dev/null && {
                        chmod 0644 "/vendor/lib/$dep" 2>/dev/null || true
                        log "Resolved dep (pass $pass): $dep from $search_dir"
                        added=1
                    }
                fi
            done
        done
        [ "$added" -eq 0 ] && break
    done
}

# 2. 临时只读挂载 vendor，补齐运行期 .so 与 vendor 补丁日期
if [ -e /dev/block/mapper/vendor ]; then
    mkdir -p /v /vendor/lib /vendor/lib/hw /vendor/etc
    if mount -t ext4 -o ro /dev/block/mapper/vendor /v 2>/dev/null; then
        log "Mounted /dev/block/mapper/vendor -> /v"

        if [ -f /v/build.prop ]; then
            ven_patch=$(grep -m1 '^ro.vendor.build.security_patch=' /v/build.prop | cut -d= -f2 | tr -d '\r')
            if [ -n "$ven_patch" ]; then
                "$SETPROP" ro.vendor.build.security_patch "$ven_patch"
                log "Set ro.vendor.build.security_patch=$ven_patch"
            fi
        fi

        # gatekeeper HAL 实现库（hw_get_module 动态加载）
        for gk in /v/lib/hw/gatekeeper*.so; do
            [ -e "$gk" ] || continue
            cp -L "$gk" /vendor/lib/hw/ 2>/dev/null && chmod 0644 "/vendor/lib/hw/$(basename "$gk")" 2>/dev/null && log "Copied $(basename "$gk") -> /vendor/lib/hw/"
        done

        # drmfs 配置
        if [ -f /v/etc/gpfspath_oem_config.xml ] && [ ! -e /vendor/etc/gpfspath_oem_config.xml ]; then
            cp -L /v/etc/gpfspath_oem_config.xml /vendor/etc/ 2>/dev/null
        fi

        # 显式补齐 qseecomd/libdrmfs/libQBTA_handler 的已知依赖与 dlopen 监听库
        for lib in \
            libdiag.so \
            libxml2.so \
            vendor.qti.hardware.powerstateservice@1.0.so \
            librpmb.so \
            libssd.so \
            libdrmtime.so \
            libGPreqcancel.so \
            libops.so \
            libqisl.so \
            libspl.so \
            libsecureui.so \
            libion.so
        do
            copy_if_missing "/v/lib/$lib" /vendor/lib
        done

        # 递归补齐传递依赖
        resolve_deps_from_dir /v/lib
        for vndk in /v/lib/vndk*; do
            [ -d "$vndk" ] && resolve_deps_from_dir "$vndk"
        done

        umount /v 2>/dev/null
        rmdir /v 2>/dev/null
        log "Unmounted /v"
    else
        log "WARN: Failed to mount /dev/block/mapper/vendor"
    fi
else
    log "WARN: /dev/block/mapper/vendor not found"
fi

# 3. 临时只读挂载 system，同步系统版本与安全补丁日期，并兜底 VNDK 共享库
if [ -e /dev/block/mapper/system ]; then
    mkdir -p /s
    if mount -t ext4 -o ro /dev/block/mapper/system /s 2>/dev/null; then
        log "Mounted /dev/block/mapper/system -> /s"

        sys_prop=""
        if [ -f /s/system/build.prop ]; then
            sys_prop=/s/system/build.prop
        elif [ -f /s/build.prop ]; then
            sys_prop=/s/build.prop
        fi

        if [ -n "$sys_prop" ]; then
            os_ver=$(grep -m1 '^ro.build.version.release=' "$sys_prop" | cut -d= -f2 | tr -d '\r')
            sec_patch=$(grep -m1 '^ro.build.version.security_patch=' "$sys_prop" | cut -d= -f2 | tr -d '\r')
            if [ -n "$os_ver" ]; then
                "$SETPROP" ro.build.version.release "$os_ver"
                log "Set ro.build.version.release=$os_ver"
            fi
            if [ -n "$sec_patch" ]; then
                "$SETPROP" ro.build.version.security_patch "$sec_patch"
                log "Set ro.build.version.security_patch=$sec_patch"
            fi
        fi

        # 兜底解析仍在 /system/lib 或 VNDK 中的缺失库（如 libxml2.so）
        resolve_deps_from_dir /s/system/lib
        for vndk in /s/system/apex/com.android.vndk*/lib /s/system/system_ext/apex/com.android.vndk*/lib; do
            [ -d "$vndk" ] && resolve_deps_from_dir "$vndk"
        done

        umount /s 2>/dev/null
        rmdir /s 2>/dev/null
        log "Unmounted /s"
    else
        log "WARN: Failed to mount /dev/block/mapper/system"
    fi
else
    log "WARN: /dev/block/mapper/system not found"
fi

# 4. 只读挂载固件分区与 persist（供 libkeymasterdeviceutils / libdrmfs 读取 TA 与持久化数据）
if [ -e /dev/block/bootdevice/by-name/modem ]; then
    mkdir -p /vendor/firmware_mnt
    mount -t vfat -o ro,shortname=lower,uid=1000,gid=1000,dmask=227,fmask=337 /dev/block/bootdevice/by-name/modem /vendor/firmware_mnt 2>/dev/null || \
        mount -o ro /dev/block/bootdevice/by-name/modem /vendor/firmware_mnt 2>/dev/null || true
    log "Mounted modem -> /vendor/firmware_mnt"
fi

if [ -e /dev/block/bootdevice/by-name/persist ]; then
    mkdir -p /mnt/vendor/persist
    mount -t ext4 -o ro /dev/block/bootdevice/by-name/persist /mnt/vendor/persist 2>/dev/null || true
    log "Mounted persist -> /mnt/vendor/persist"
fi

# 5. 通知 init 拉起 qseecomd -> keymaster/gatekeeper
setprop crypto.ready 1
log "Done: crypto.ready=$(getprop crypto.ready)"
exit 0
