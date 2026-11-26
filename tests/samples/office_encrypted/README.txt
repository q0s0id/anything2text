msoffcrypto_agile.{docx,xlsx,pptx}: tests/samples/office/sample.* encrypted with msoffcrypto-tool 5.x
(OOXMLFile.encrypt, ECMA-376 Agile AES-256/SHA-512), password "Пароль-1". Independent fixture for a2t decryption.
agile_features.xlsb: tests/samples/office/features.xlsb encrypted by tools/gen_xlsb_samples.py with msoffcrypto-tool
(ECMA-376 Agile), password "xlsb-пароль". Random salt, so regenerating changes the bytes.
