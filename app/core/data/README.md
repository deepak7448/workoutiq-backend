`common_passwords.txt.gz`: the 10,000 most common passwords (lower-cased), one per line. Taken from the first
10,000 lines of Django 4.2's `django/contrib/auth/common-passwords.txt.gz` (BSD-3-Clause; list compiled by Royce
Williams). Bundled so the register check never calls the network (ARCHITECTURE §6.1).

`AppleRootCA-G3.cer`: Apple Root CA - G3 (DER), from https://www.apple.com/certificateauthority/ (downloaded
2026-12-11; SHA-256 fingerprint `63:34:3A:BF:B8:9A:6A:03:EB:B5:7E:9B:3F:5F:A7:BE:7C:4F:5C:75:6F:30:17:B3:A8:C4:88:C3:65:3E:91:79`,
valid to 2039). A public certificate, not a secret: the App Store's signed transactions and notifications
chain up to it (`app/clients/app_store.py`). Check the fingerprint again if the file is ever replaced.
