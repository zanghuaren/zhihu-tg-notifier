from __future__ import annotations

import base64
import json
import pathlib
import unittest

from zhihu_protocol import (
    ENCRYPT_VERSION,
    RUID_AES128_IV,
    RUID_AES128_KEY,
    aes_cbc_pkcs7_decrypt,
    aes_cbc_pkcs7_encrypt,
    cloudid_encrypt_without_securekey,
    compute_rsp_hash,
    decrypt_dfp_header,
    decrypt_sensitive_body,
    decrypt_st_ruid,
    encrypt_dfp_header,
    encrypt_sensitive_body,
    generate_zse96_headers,
    sign_cloudid_request,
    sign_oauth_authorisation,
    sort_cloudid_form_body,
)

FIXTURES_PATH = pathlib.Path(__file__).resolve().parent / "fixtures" / "protocol_vectors.json"


class TestZhihuProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fixtures = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))

    def test_device_laes_vectors(self) -> None:
        for vec in self.fixtures["deviceVerifiedVectors"]["laesVectors"]:
            raw = vec["plaintextUtf8"].encode("utf-8")
            ct = aes_cbc_pkcs7_encrypt(raw)
            self.assertEqual(ct.hex(), vec["sf0abOutHex"])
            self.assertEqual(base64.b64encode(ct).decode("ascii"), vec["sf0abOutB64"])
            self.assertEqual(aes_cbc_pkcs7_decrypt(ct), raw)

    def test_sensitive_body_encrypt_roundtrip(self) -> None:
        body = b"client_id=test&grant_type=password&timestamp=1700000000"
        res = encrypt_sensitive_body(body)
        self.assertEqual(res["X-Zse-93"], ENCRYPT_VERSION)
        self.assertEqual(
            res["encrypted_body_b64"],
            "JOuQW6jphVGclnXhnzjxswmCK4VXC+KP9y+Uuh4i8Omf01hJd0gZy9IrdOkXcx1lVa2E7jQMxe+l+5TcZcyCRQ==",
        )
        self.assertEqual(decrypt_sensitive_body(res["encrypted_body_b64"]), body)

    def test_zse96_get_and_post_vectors(self) -> None:
        get_res = generate_zse96_headers(
            url="https://api.zhihu.com/topstory/hot-lists/total?limit=2",
            app_version="11.20.0",
            authorization="oauth demo_client_id",
            x_udid="demo_udid_001",
        )
        self.assertEqual(
            get_res["signing_string"],
            "101_1_1.0+/topstory/hot-lists/total?limit=2+11.20.0+oauth demo_client_id+demo_udid_001",
        )
        self.assertEqual(get_res["X-Zse-93"], "101_1_1.0")
        self.assertEqual(
            get_res["X-Zse-96"],
            "1.0_Ghkx46Tm+ZNwz0fVLTRs+gSDb+WCYHxQUTNrGOoJffJr7+TJYzUE0JZhpHxAQEgU",
        )

        post_res = generate_zse96_headers(
            url="https://api.zhihu.com/search/preset_words?w=1",
            app_version="11.20.0",
            authorization="Bearer demo_token_002",
            x_udid="demo_udid_002",
            body=b"q=android",
        )
        self.assertEqual(
            post_res["signing_string"],
            "101_1_1.0+/search/preset_words?w=1+11.20.0+Bearer demo_token_002+demo_udid_002+q=android",
        )
        self.assertEqual(
            post_res["X-Zse-96"],
            "1.0_JAWTiD0OSzYWdxJVAdBCwHl2yvAFlMOy59D6UUf6h4e4Uita8jhfAxd/pOnqf8zL",
        )

    def test_zse96_skips_body_over_4096_bytes(self) -> None:
        large_body = b"a" * 4097
        res = generate_zse96_headers(
            url="https://api.zhihu.com/feed",
            app_version="11.20.0",
            x_udid="demo_udid",
            body=large_body,
        )
        self.assertEqual(res["signing_string"], "101_1_1.0+/feed+11.20.0+demo_udid")

    def test_device_cloudid_vectors(self) -> None:
        cid_vecs = self.fixtures["deviceVerifiedVectors"]["cloudIdEncryptVectors"]
        for vec in cid_vecs:
            if "args" in vec:
                sig = sign_cloudid_request(*vec["args"])
                self.assertEqual(sig, vec["expectedHex"])
            elif "withoutSecureKeyInput" in vec:
                b64 = cloudid_encrypt_without_securekey(vec["withoutSecureKeyInput"])
                self.assertEqual(b64, vec["expectedB64"])

        unsorted = "app_version=11.20.0&app_build=42010"
        self.assertEqual(sort_cloudid_form_body(unsorted), "app_build=42010&app_version=11.20.0")

    def test_oauth_rsp_hash_ruid_and_dfp_roundtrip(self) -> None:
        oauth_sig = sign_oauth_authorisation(
            grant_type="password",
            client_id="client_demo",
            source="com.zhihu.android",
            timestamp="1700000000",
            client_secret="test_secret_key",
        )
        self.assertEqual(len(oauth_sig), 40)

        rsp_hash = compute_rsp_hash("oauth client_demo", "udid_demo")
        self.assertEqual(len(rsp_hash), 64)

        sample_ruid_plain = b"zst82_token_demo|zst81_token_demo"
        sample_ruid_b64 = base64.b64encode(
            aes_cbc_pkcs7_encrypt(sample_ruid_plain, key=RUID_AES128_KEY, iv=RUID_AES128_IV)
        ).decode("ascii")
        decoded_ruid = decrypt_st_ruid(sample_ruid_b64)
        self.assertEqual(decoded_ruid["X-ZST-82"], "zst82_token_demo")
        self.assertEqual(decoded_ruid["X-ZST-81"], "zst81_token_demo")

        aes256_key = b"0123456789abcdef0123456789abcdef"
        payload = '{"device":"chopin","sdk":33}'
        dfp_hdr = encrypt_dfp_header(payload, aes256_key)
        self.assertEqual(decrypt_dfp_header(dfp_hdr, aes256_key), payload)


if __name__ == "__main__":
    unittest.main()
