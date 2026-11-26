"""Password-encrypted PDF fixtures made with pypdf (independent encryptor; dev tool only, needs `pip install pypdf`).
Writes tests/samples/pdf_encrypted/*.pdf from tests/samples/pdf/basic.pdf:
  aes256_r6_user.pdf   AES-256 R6, user "Пароль user", owner "owner-pw"
  aes256_r6_empty.pdf  AES-256 R6, empty user password (open without password, owner "owner-pw") - very common in the wild
  aes256_r5_user.pdf   AES-256 R5 (Acrobat 9 extension level 3), user "user5"
  aes128_user.pdf      AES-128 (V4 R4), user "user128", owner "own128"
  rc4_128_owner.pdf    RC4-128 (V2 R3), user "u-rc4", owner "o-rc4"
Run with /workspace/a2t-devvenv/bin/python tools/gen_pdf_encrypted_samples.py"""
import os

from pypdf import PdfReader, PdfWriter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "tests", "samples", "pdf", "basic.pdf")
OUT = os.path.join(ROOT, "tests", "samples", "pdf_encrypted")

CASES = {
    "aes256_r6_user.pdf": ("Пароль user", "owner-pw", "AES-256"),
    "aes256_r6_empty.pdf": ("", "owner-pw", "AES-256"),
    "aes256_r5_user.pdf": ("user5", "owner5", "AES-256-R5"),
    "aes128_user.pdf": ("user128", "own128", "AES-128"),
    "rc4_128_owner.pdf": ("u-rc4", "o-rc4", "RC4-128"),
}


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, (user, owner, alg) in CASES.items():
        w = PdfWriter(clone_from=PdfReader(SRC))
        w.add_metadata({"/Title": "Encrypted " + alg})
        w.encrypt(user_password=user, owner_password=owner, algorithm=alg)
        with open(os.path.join(OUT, name), "wb") as f:
            w.write(f)
        print(name)


if __name__ == "__main__":
    main()
