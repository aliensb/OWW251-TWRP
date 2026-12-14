#
# OPPO Watch X2 (OWW251) device config
#
# recovery/root/** 由 TARGET_RECOVERY_DEVICE_DIRS 自动拷进 recovery ramdisk：
#   recovery/root/system/etc/{recovery,twrp}.fstab   mount / fastbootd 用
#   recovery/root/init.recovery.qcom*.rc             建 /dev/block 链接、UDC 名兜底
#   recovery/root/system/bin/rebootedl.sh            EDL 兜底脚本
#

LOCAL_PATH := device/oppo/OWW251

# TWRP 认设备名用，避免刷入时提示不匹配
PRODUCT_PROPERTY_OVERRIDES += \
    ro.twrp.target.devices=OWW251

# ---------------------------------------------------------------------------
# FBE v2 解密所需的高通 32 位 vendor HAL 与基础依赖库
# 注意：Android 11 recovery 需将 HAL 可执行文件放在 /system/bin 下以规避 vendor
# linker namespace 限制；其余运行期传递依赖由 prepdecrypt.sh 从只读 /vendor 补齐。
# ---------------------------------------------------------------------------
PRODUCT_COPY_FILES += \
    $(LOCAL_PATH)/prebuilt/vendor/bin/qseecomd:$(TARGET_COPY_OUT_RECOVERY)/root/system/bin/qseecomd \
    $(LOCAL_PATH)/prebuilt/vendor/bin/hw/android.hardware.keymaster@4.1-service-qti:$(TARGET_COPY_OUT_RECOVERY)/root/system/bin/android.hardware.keymaster@4.1-service-qti \
    $(LOCAL_PATH)/prebuilt/vendor/bin/hw/android.hardware.gatekeeper@1.0-service-qti:$(TARGET_COPY_OUT_RECOVERY)/root/system/bin/android.hardware.gatekeeper@1.0-service-qti \
    $(LOCAL_PATH)/prebuilt/vendor/bin/hw/vendor.qti.hardware.qseecom@1.0-service:$(TARGET_COPY_OUT_RECOVERY)/root/system/bin/vendor.qti.hardware.qseecom@1.0-service \
    $(LOCAL_PATH)/prebuilt/system/lib/libion.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/libion.so \
    $(LOCAL_PATH)/prebuilt/vendor/lib/libQSEEComAPI.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/libQSEEComAPI.so \
    $(LOCAL_PATH)/prebuilt/vendor/lib/libqtikeymaster4.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/libqtikeymaster4.so \
    $(LOCAL_PATH)/prebuilt/vendor/lib/libkeymasterutils.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/libkeymasterutils.so \
    $(LOCAL_PATH)/prebuilt/vendor/lib/libkeymasterdeviceutils.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/libkeymasterdeviceutils.so \
    $(LOCAL_PATH)/prebuilt/vendor/lib/libkeymasterprovision.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/libkeymasterprovision.so \
    $(LOCAL_PATH)/prebuilt/vendor/lib/libqcbor.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/libqcbor.so \
    $(LOCAL_PATH)/prebuilt/vendor/lib/libdrmfs.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/libdrmfs.so \
    $(LOCAL_PATH)/prebuilt/vendor/lib/libQBTA_handler.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/libQBTA_handler.so \
    $(LOCAL_PATH)/prebuilt/vendor/lib/vendor.qti.hardware.qseecom@1.0.so:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/lib/vendor.qti.hardware.qseecom@1.0.so \
    $(LOCAL_PATH)/prebuilt/vendor/etc/vintf/manifest.xml:$(TARGET_COPY_OUT_RECOVERY)/root/vendor/etc/vintf/manifest.xml

