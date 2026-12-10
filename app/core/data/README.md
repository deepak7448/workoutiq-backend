`common_passwords.txt.gz`: the 10,000 most common passwords (lower-cased), one per line. Taken from the first
10,000 lines of Django 4.2's `django/contrib/auth/common-passwords.txt.gz` (BSD-3-Clause; list compiled by Royce
Williams). Bundled so the register check never calls the network (ARCHITECTURE §6.1).
