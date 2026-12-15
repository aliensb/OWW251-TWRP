#!/usr/bin/env python3
"""Patch TWRP android-11 FsCrypt.cpp for Qualcomm Keymaster 4.1 wrappedkey_v0.

In recovery mode we only need to unwrap and install existing DE/CE keys
(/data/unencrypted/key, user_keys/de/0, user_keys/ce/0). Generating a fresh
ephemeral per_boot_key via Keymaster generateKey() fails with -49 on OWW251
QTI Keymaster 4.1 TA and is unnecessary in recovery (/data/per_boot is recreated
by normal Android vold on every boot). Skip per_boot_key cleanly without
modifying KeyStorage.cpp or sending non-standard tags to TrustZone.
"""
from pathlib import Path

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

fc_path.write_text(fc.replace(old_fc, new_fc, 1), encoding="utf-8")
print("Patched FsCrypt.cpp successfully (skipped per_boot_key generation in recovery)")
