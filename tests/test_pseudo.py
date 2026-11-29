import unittest

import support  # noqa: F401  (sys.path)
from himbo.detect import DetectorConfig, detect, shannon
from himbo.pseudo import LeakError, Vault

CFG = DetectorConfig(terms={"user": ["mgarcia"], "name": ["Martín García", "Lucía"], "host": ["casa-srv"]})


def kinds(text, cfg=CFG):
    return [(s.kind, s.value) for s in detect(text, cfg)]


class DetectTest(unittest.TestCase):
    def test_network_identifiers(self):
        self.assertEqual(kinds("from 192.168.1.40 to 100.101.102.103"),
                         [("ip4", "192.168.1.40"), ("ip4", "100.101.102.103")])
        self.assertEqual(kinds("addr 2a01:4f8:c0c:1::7/64"), [("ip6", "2a01:4f8:c0c:1::7")])
        self.assertEqual(kinds("mac A4-83-E7-11-22-33"), [("mac", "A4-83-E7-11-22-33")])
        self.assertEqual(kinds("mail lucia.p@gmail.com"), [("email", "lucia.p@gmail.com")])
        self.assertEqual(kinds("https://casa-srv.tail1234.ts.net/x"), [("host", "casa-srv.tail1234.ts.net")])

    def test_not_identifying(self):
        text = ("bind 127.0.0.1:8080 and 0.0.0.0, mask 255.255.255.0, ::1, version 1.17.8, "
                "at 12:30:45, digest sha256:95599340ee92748fc3186f1b4bbe35e37b37956cd25e1954637a4eec34545f3f, "
                "commit 3d3c42e5aac5ba805825da76410c181273ba90b1, model Qwen3-30B-A3B-Instruct-2507-Q4_K_M, "
                "env ${API_KEY:?missing}, token = ${TOKEN}, password: <change-me>")
        self.assertEqual(kinds(text), [])

    def test_false_positives_found_on_real_files(self):
        text = ("PubkeyAcceptedAlgorithms sk-ssh-ed25519@openssh.com,sk-ecdsa-sha2-nistp256@openssh.com\n"
                "dns 9.9.9.9#dns.quad9.net 2620:fe::fe 1.1.1.1\n"
                "listen ::ffff:127.0.0.1 and grep -E '^\\[?::ffff:127\\.'\n"
                "url https://huggingface.co/ggml-org/gpt-oss-20b-GGUF/resolve/41e8a94d15d62070b36cf4553a0250717ecf46b8/gpt-oss-20b-MXFP4.gguf\n"
                "# secretos: generados en el servidor\n")
        self.assertEqual(kinds(text), [])

    def test_code_is_not_a_secret(self):
        code = ("const password: this.configService.password;\ntoken = dto.token\n"
                "apiKey: opts?.[keyName], secret: hashedPassword, password = new_password)\n"
                "token: [redacted]")
        self.assertEqual(kinds(code), [])
        # the value must be on the same line, and markdown code is not a value
        self.assertEqual(kinds("secrets:\n    runs-on: ubuntu-24.04"), [])
        self.assertEqual(kinds("never reads your credentials: `claude` does"), [])
        self.assertEqual(kinds("password: correcthorsebatterystaple"),
                         [("secret", "correcthorsebatterystaple")])  # a long passphrase still counts

    def test_still_detected_next_to_the_exceptions(self):
        self.assertEqual(kinds("my vps 51.15.20.30 and fe80::1."), [("ip4", "51.15.20.30"), ("ip6", "fe80::1")])
        self.assertEqual(kinds("password: hunter22hunter"), [("secret", "hunter22hunter")])
        b64 = "kQ2mPa0vB7nT3yL9wE4rU6iO1sDdZx81/Ab9Cd7Ef5Gh3"
        self.assertEqual(kinds(f"blob {b64} end")[0][0], "secret")

    def test_pseudonym_ranges_are_not_detected_again(self):
        text = "198.18.0.40 2001:db8::1 02:00:00:00:00:01 email1@mail.example.invalid node1.example.invalid"
        self.assertEqual(kinds(text), [])

    def test_secrets(self):
        for s in ["sk-ant-api03-abcdefghijklmnopqrstuvwxyz", "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
                  "tskey-auth-kXyZ123456", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk",
                  "$6$rounds=5000$saltsalt$hashhashhash", "sc_abcdefghijklmnop1234"]:
            self.assertEqual(kinds(f"x {s} y"), [("secret", s)], s)
        self.assertEqual(kinds("DB_PASSWORD=hunter22hunter"), [("secret", "hunter22hunter")])
        self.assertEqual(kinds('"api_key": "a8f9Qx77mmPPl2"'), [("secret", "a8f9Qx77mmPPl2")])
        key = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----"
        self.assertEqual(kinds(key), [("secret", key)])
        # high entropy base64, no keyword
        self.assertEqual(kinds("x Zx81kQ2mPa0vB7nT3yL9wE4rU6iO1sDdQ y")[0][0], "secret")

    def test_dictionary_is_case_and_accent_insensitive_with_word_boundaries(self):
        self.assertEqual(kinds("MARTIN GARCIA y lucia, /home/mgarcia/x"),
                         [("t:name", "MARTIN GARCIA"), ("t:name", "lucia"), ("t:user", "mgarcia")])
        self.assertEqual(kinds("mgarcias casa-srv2 xlucia"), [])

    def test_longest_span_wins(self):
        self.assertEqual(kinds("mgarcia@gmail.com"), [("email", "mgarcia@gmail.com")])

    def test_shannon(self):
        self.assertLess(shannon("aaaaaaaa"), 0.1)
        self.assertGreater(shannon("Zx81kQ2mPa0vB7nT"), 3.5)


class VaultTest(unittest.TestCase):
    TEXT = ("Martín García (mgarcia@gmail.com) logs into casa-srv.tail1234.ts.net from 192.168.1.40 "
            "and 192.168.1.41; key DB_PASSWORD=hunter22hunter; home /home/mgarcia; MGARCIA; Mgarcia")

    def test_roundtrip(self):
        v = Vault()
        p = v.pseudonymize(self.TEXT, CFG)
        for real in ("García", "mgarcia", "192.168", "hunter22", "tail1234"):
            self.assertNotIn(real, p)
        self.assertEqual(v.restore(p), self.TEXT)

    def test_stable_and_case_preserving(self):
        v = Vault()
        a = v.pseudonymize("mgarcia MGARCIA Mgarcia", CFG)
        self.assertEqual(a, "user1 USER1 User1")
        self.assertEqual(v.pseudonymize("again mgarcia", CFG), "again user1")

    def test_user_at_internal_host_keeps_its_structure(self):
        p = Vault().pseudonymize("sftp:mgarcia@nas.tail4e2a.ts.net:/backups", CFG)
        self.assertEqual(p, "sftp:user1@node1.example.invalid:/backups")

    def test_emails_and_users_do_not_share_a_pseudonym(self):
        p = Vault().pseudonymize("lucia.p@gmail.com and mgarcia", CFG)
        self.assertEqual(p, "email1@mail.example.invalid and user1")

    def test_subnets_are_preserved(self):
        v = Vault()
        p = v.pseudonymize("192.168.1.40 192.168.1.41 10.0.0.1 192.168.1.0/24", CFG)
        a, b, c, net = p.split()
        self.assertEqual(a.rsplit(".", 1)[0], b.rsplit(".", 1)[0])
        self.assertNotEqual(a.rsplit(".", 1)[0], c.rsplit(".", 1)[0])
        self.assertTrue(net.endswith(".0/24") and net.startswith(a.rsplit(".", 1)[0]))

    def test_avoids_tokens_already_in_text(self):
        v = Vault()
        p = v.pseudonymize("user1 is a literal and mgarcia is real", CFG)
        self.assertTrue(p.startswith("user1 is a literal"))
        self.assertNotIn("and user1 ", p)
        self.assertEqual(v.restore(p).split(" and ")[1], "mgarcia is real")

    def test_restore_is_single_pass_and_longest_first(self):
        v = Vault()
        p = v.pseudonymize("casa-srv and mgarcia@gmail.com and x.lan", CFG)
        self.assertEqual(v.restore(p), "casa-srv and mgarcia@gmail.com and x.lan")
        # ip token prefix must not match inside a longer address
        v2 = Vault()
        t = v2.pseudonymize("192.168.1.4", CFG)
        self.assertEqual(v2.restore(t + "5"), t + "5")

    def test_persistence(self):
        v = Vault()
        p = v.pseudonymize(self.TEXT, CFG)
        w = Vault.from_json(v.to_json())
        self.assertEqual(w.restore(p), self.TEXT)
        self.assertEqual(w.pseudonymize("mgarcia", CFG), "user1")

    def test_residual_raises(self):
        v = Vault()
        v.reverse["user1"] = "mgarcia"
        self.assertEqual(v.residual("user1 is fine", CFG), [])
        self.assertTrue(v.residual("but mgarcia is not", CFG))
        with self.assertRaises(LeakError):
            raise LeakError(v.residual("mgarcia", CFG))

    def test_allow_list(self):
        cfg = DetectorConfig(allow=["10.0.0.1"])
        self.assertEqual(Vault().pseudonymize("10.0.0.1", cfg), "10.0.0.1")


if __name__ == "__main__":
    unittest.main()
