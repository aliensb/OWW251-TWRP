#!/usr/bin/env python3
"""Patch TWRP android-11 fscrypt for Qualcomm Keymaster 4.1 wrappedkey_v0."""
from pathlib import Path

# 1. KeyStorage.cpp: Android 11 Keymaster 4.1 expects TAG_STORAGE_KEY (0x700002d2) + NoAuthRequired()
ks_path = Path("twrp/bootable/recovery/crypto/fscrypt/KeyStorage.cpp")
ks = ks_path.read_text(encoding="utf-8")
old_ks = """    auto paramBuilder = km::AuthorizationSetBuilder().AesEncryptionKey(AES_KEY_BYTES * 8);
    km::KeyParameter param1;
    param1.tag = static_cast<::android::hardware::keymaster::V4_0::Tag>(
        android::hardware::keymaster::V4_0::KM_TAG_FBE_ICE);
    param1.f.boolValue = true;
    paramBuilder.push_back(param1);
    if (!keymaster.generateKey(paramBuilder, &key_temp)) return false;"""

new_ks = """    auto paramBuilder = km::AuthorizationSetBuilder()
                            .AesEncryptionKey(AES_KEY_BYTES * 8)
                            .Authorization(km::TAG_NO_AUTH_REQUIRED);
    km::KeyParameter param1;
    param1.tag = static_cast<::android::hardware::keymaster::V4_0::Tag>(0x700002d2);
    param1.f.boolValue = true;
    paramBuilder.push_back(param1);
    if (!keymaster.generateKey(paramBuilder, &key_temp)) {
        auto fallbackBuilder = km::AuthorizationSetBuilder().AesEncryptionKey(AES_KEY_BYTES * 8);
        km::KeyParameter pIce;
        pIce.tag = static_cast<::android::hardware::keymaster::V4_0::Tag>(
            android::hardware::keymaster::V4_0::KM_TAG_FBE_ICE);
        pIce.f.boolValue = true;
        fallbackBuilder.push_back(pIce);
        if (!keymaster.generateKey(fallbackBuilder, &key_temp)) return false;
    }"""

if old_ks in ks:
    ks_path.write_text(ks.replace(old_ks, new_ks, 1), encoding="utf-8")
    print("Patched KeyStorage.cpp successfully")
else:
    print("WARN: KeyStorage.cpp pattern not found, skipping")

# 2. FsCrypt.cpp: Make ephemeral per_boot_key generation non-fatal in recovery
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

new_fc = """    KeyBuffer per_boot_key;
    if (generateStorageKey(makeGen(options), &per_boot_key)) {
        EncryptionPolicy per_boot_policy;
        if (install_storage_key(DATA_MNT_POINT, options, per_boot_key, &per_boot_policy)) {
            std::string per_boot_ref_filename = std::string("/data") + fscrypt_key_per_boot_ref;
            if (::writeStringToFile(per_boot_policy.key_raw_ref, per_boot_ref_filename))
                LOG(INFO) << "Wrote per boot key reference to:" << per_boot_ref_filename;
        }
    } else {
        LOG(WARNING) << "Skipping per_boot_key generation in recovery (non-fatal)";
    }"""

if old_fc in fc:
    fc_path.write_text(fc.replace(old_fc, new_fc, 1), encoding="utf-8")
    print("Patched FsCrypt.cpp successfully")
else:
    print("WARN: FsCrypt.cpp pattern not found, skipping")
