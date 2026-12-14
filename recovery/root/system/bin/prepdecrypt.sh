#!/system/bin/sh
#
# OPPO Watch X2 (OWW251) - FBE v2 解密前准备脚本
# 1. 等待动态分区 /dev/block/mapper/{vendor,system} 就绪
# 2. 临时只读挂载 /vendor 到 /v：
#    - 补齐缺失的 vendor 运行期 .so（如 libdiag.so / powerstateservice / librpmb /
#      libssd / android.hardware.gatekeeper@1.0-impl-qti.so 等）到独立内存盘目录 /vendor_lib
#      （避免 TWRP 挂载 /vendor 时把 /vendor/lib 下的依赖遮盖掉），随后立即卸载 /v
# 3. 临时只读挂载 /system 到 /s：
#    - 补齐 libxml2.so 依赖的 libandroidicu.so / libicuuc.so / libicui18n.so
#      （位于 /s/system/apex/com.android.art.release/lib/）到 /vendor_lib，随后卸载 /s
# 4. 只读挂载 modem -> /vendor/firmware_mnt、persist -> /mnt/vendor/persist（供 TZ/Keymaster/drmfs）
# 5. 设置 crypto.ready=1 拉起 qseecomd -> keymaster-4-1-qti / gatekeeper-1-0-qti

LOGFILE=/tmp/prepdecrypt.log
TWLOG=/tmp/recovery.log

log() {
    echo "I:prepdecrypt::$*" >> "$LOGFILE"
    echo "I:prepdecrypt::$*" >> "$TWLOG"
}

if [ "$(getprop crypto.ready)" = "1" ]; then
    exit 0
fi

log "Starting OWW251 prepdecrypt"

# 1. 若动态分区 dm 设备尚未创建，立即通过 lptools 映射（早于 TWRP 启动时直接就绪）
if [ ! -e /dev/block/mapper/vendor ] && [ -x /system/bin/lptools ]; then
    log "Mapping vendor/system via lptools"
    /system/bin/lptools map vendor >/dev/null 2>&1 || true
    /system/bin/lptools map system >/dev/null 2>&1 || true
fi

i=0
while [ ! -e /dev/block/mapper/vendor ] && [ "$i" -lt 8 ]; do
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
            /vendor_lib/*.so \
            /vendor_lib/hw/*.so
        do
            [ -f "$bin" ] || continue
            deps=$(grep -aoE '[A-Za-z0-9._@+-]+\.so' "$bin" 2>/dev/null | sort -u)
            for dep in $deps; do
                if [ ! -e "/system/lib/$dep" ] && [ ! -e "/vendor_lib/$dep" ] && [ -e "$search_dir/$dep" ]; then
                    cp -L "$search_dir/$dep" "/vendor_lib/$dep" 2>/dev/null && {
                        chmod 0644 "/vendor_lib/$dep" 2>/dev/null || true
                        log "Resolved dep (pass $pass): $dep from $search_dir"
                        added=1
                    }
                fi
            done
        done
        [ "$added" -eq 0 ] && break
    done
}

mkdir -p /vendor_lib /vendor_lib/hw /vendor/lib/hw /vendor/etc

# 2. 临时只读挂载 vendor，补齐运行期 .so 到 /vendor_lib（不被 /vendor 挂载遮盖）
if [ -e /dev/block/mapper/vendor ]; then
    mkdir -p /v
    if mount -t ext4 -o ro /dev/block/mapper/vendor /v 2>/dev/null; then
        log "Mounted /dev/block/mapper/vendor -> /v"

        # gatekeeper / qseecom HIDL passthrough 实现库（同时放到 /vendor_lib/hw 与 /vendor/lib/hw）
        for impl in \
            /v/lib/hw/android.hardware.gatekeeper@1.0-impl-qti.so \
            /v/lib/hw/vendor.qti.hardware.qseecom@1.0-impl.so \
            /v/lib/hw/gatekeeper*.so
        do
            [ -e "$impl" ] || continue
            bname=$(basename "$impl")
            cp -L "$impl" "/vendor_lib/hw/$bname" 2>/dev/null && chmod 0644 "/vendor_lib/hw/$bname" 2>/dev/null
            cp -L "$impl" "/vendor/lib/hw/$bname" 2>/dev/null && chmod 0644 "/vendor/lib/hw/$bname" 2>/dev/null
            log "Copied HAL impl $bname"
        done

        # drmfs 配置（必须 0644，否则 qseecomd 降权后报 Permission denied）
        if [ -f /v/etc/gpfspath_oem_config.xml ]; then
            cp -L /v/etc/gpfspath_oem_config.xml /vendor/etc/gpfspath_oem_config.xml 2>/dev/null && \
                chmod 0644 /vendor/etc/gpfspath_oem_config.xml 2>/dev/null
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
            copy_if_missing "/v/lib/$lib" /vendor_lib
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

# 3. 临时只读挂载 system，补齐 libxml2.so 所需的 ICU 共享库与 VNDK 缺失库
if [ -e /dev/block/mapper/system ]; then
    mkdir -p /s
    if mount -t ext4 -o ro /dev/block/mapper/system /s 2>/dev/null; then
        log "Mounted /dev/block/mapper/system -> /s"

        # 实机验证：/system/lib/libxml2.so 依赖 libandroidicu.so（位于 ART APEX 中）
        for icudir in \
            /s/system/apex/com.android.art.release/lib \
            /s/system/apex/com.android.art*/lib \
            /s/system/apex/com.android.i18n*/lib \
            /s/system/lib
        do
            [ -d "$icudir" ] || continue
            for lib in libandroidicu.so libicuuc.so libicui18n.so; do
                copy_if_missing "$icudir/$lib" /vendor_lib
            done
        done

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
