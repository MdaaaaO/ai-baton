"""submit-review.sh `preview`: it prints what will be posted, every inline comment in full (#842), warns on an
inline comment over 350 characters (#847) and refuses an inline anchor outside its file's patch (#783).

Against a stub `gh` on PATH in a temp dir, never GitHub. Stdlib unittest."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SUBMIT = KIT / "skills" / "pr-review" / "scripts" / "submit-review.sh"
REPO = "acme/widgets"
PR = "9"
HEAD = "a" * 40
BASE = "b" * 40

GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
shift
path=""
while [ $# -gt 0 ]; do
  case "$1" in
    -X|-H|-f|-F|--input) shift 2 ;;
    --paginate) shift ;;
    *) [ -z "$path" ] && path=$1; shift ;;
  esac
done
case "$path" in
  */pulls/*/files\?per_page=100) printf '%s\n' "$STUB_FILES_JSON"; exit 0 ;;
  */pulls/*) printf '%s\n' "$STUB_PR_JSON"; exit 0 ;;
  *) echo "stub gh: unhandled api path: $path" >&2; exit 9 ;;
esac
"""

# new file lines 1..4 on the right (a `+1,4` hunk) and old lines 10..11 on the left (`-10,2`), a second hunk `+20,0`
PATCH = "@@ -1,0 +1,4 @@\n+a\n+b\n+c\n+d\n@@ -10,2 +20,0 @@\n-x\n-y"
FILES = [{"filename": "a.txt", "status": "modified", "patch": PATCH}]
# two hunks with context lines: RIGHT 1..4 and 21..23, LEFT 1..3 and 20..22 (the removed line is LEFT 21)
PATCH2 = "@@ -1,3 +1,4 @@\n a\n+b\n c\n d\n@@ -20,3 +21,3 @@\n x\n-y\n+z\n w"
FILES2 = [{"filename": "k.py", "status": "modified", "patch": PATCH2},
          {"filename": "one.txt", "status": "modified", "patch": "@@ -1 +1 @@\n-o\n+n"}]


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class PreviewShowsWhatPosts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prreview-preview-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        env_dir.mkdir(parents=True)
        env_dir.joinpath("config.json").write_text(json.dumps({"github": {"review_bot": "", "sandbox_token_prefix": ""}}))
        state = self.tmp / "ws" / ".context" / "state" / "pr-review"
        state.mkdir(parents=True)
        state.joinpath("config.json").write_text(json.dumps({"footer": "", "auto_approve": {"mode": "off"}}))
        self.log = self.tmp / "gh.log"

    def env(self, files):
        return {
            **{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")},
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": "tester",
            "STUB_LOG": str(self.log), "STUB_FILES_JSON": json.dumps(files),
            "STUB_PR_JSON": json.dumps({"head": {"sha": HEAD}, "base": {"sha": BASE}, "state": "open",
                                        "user": {"login": "alice"}}),
        }

    def preview(self, comments, files=FILES):
        req = self.tmp / "req.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": "", "comments": comments}))
        env = self.env(files)
        return subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                               "--request", str(req)], env=env, capture_output=True, text=True, timeout=30)

    def test_prints_every_line_of_a_multiline_comment_and_a_300_char_line(self):
        body = "first line\nSECOND LINE the human must see\nthird"
        long_one = "z" * 300
        r = self.preview([{"path": "a.txt", "line": 1, "body": body}, {"path": "a.txt", "line": 2, "body": long_one}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("  - a.txt:1 [RIGHT]\n      first line\n      SECOND LINE the human must see\n      third\n", r.stdout)
        self.assertIn("      " + long_one + "\n", r.stdout)

    def test_warns_on_700_chars_and_not_on_350(self):
        r = self.preview([{"path": "a.txt", "line": 3, "body": "y" * 700}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("warning: inline comment 1 (a.txt:3) is 700 characters", r.stderr)
        r = self.preview([{"path": "a.txt", "line": 3, "body": "y" * 350}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("inline comment 1", r.stderr)
        self.assertIn("digest:", r.stdout)

    def test_accepts_anchors_inside_the_patch(self):
        for c in ({"path": "a.txt", "line": 4, "side": "RIGHT", "body": "ok"},
                  {"path": "a.txt", "line": 1, "start_line": 1, "body": "ok"},
                  {"path": "a.txt", "line": 11, "side": "LEFT", "body": "ok"},
                  {"path": "a.txt", "line": 11, "side": "LEFT", "start_line": 10, "start_side": "LEFT", "body": "ok"}):
            r = self.preview([c])
            self.assertEqual(r.returncode, 0, f"{c}: {r.stdout}{r.stderr}")

    def test_refuses_anchors_outside_the_patch_with_one_line(self):
        for c in ({"path": "a.txt", "line": 5, "body": "x"},                                      # RIGHT past +1,4
                  {"path": "a.txt", "line": 10, "side": "RIGHT", "body": "x"},                    # a LEFT-only number
                  {"path": "a.txt", "line": 12, "side": "LEFT", "body": "x"},                     # LEFT past -10,2
                  {"path": "a.txt", "line": 2, "side": "LEFT", "body": "x"},                      # RIGHT-only number
                  {"path": "a.txt", "line": 2, "start_line": 9, "start_side": "RIGHT", "body": "x"},  # start_line out
                  {"path": "a.txt", "line": 20, "body": "x"}):                                    # +20,0 holds no line
            r = self.preview([c])
            self.assertEqual(r.returncode, 2, f"{c}: {r.stdout}{r.stderr}")
            self.assertIn("outside the file's patch", r.stderr)
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
            self.assertNotIn("digest:", r.stdout)

    def test_multiline_anchors_accept_what_github_accepts(self):
        for c in ({"path": "k.py", "line": 2, "body": "added line"},
                  {"path": "k.py", "line": 3, "body": "context line inside the hunk"},
                  {"path": "k.py", "line": 4, "start_line": 2, "body": "range in one hunk"},
                  {"path": "k.py", "line": 22, "start_line": 21, "body": "range in the second hunk"},
                  {"path": "k.py", "line": 21, "side": "LEFT", "body": "removed line"},
                  {"path": "k.py", "line": 22, "side": "LEFT", "start_line": 20, "start_side": "LEFT", "body": "left range"},
                  {"path": "one.txt", "line": 1, "body": "omitted counts RIGHT"},
                  {"path": "one.txt", "line": 1, "side": "LEFT", "body": "omitted counts LEFT"}):
            r = self.preview([c], files=FILES2)
            self.assertEqual(r.returncode, 0, f"{c}: {r.stdout}{r.stderr}")

    def test_multiline_anchors_refuse_what_github_refuses(self):
        for c, why in (({"path": "k.py", "line": 22, "start_line": 2, "body": "x"}, "crosses hunks"),
                       ({"path": "k.py", "line": 2, "start_line": 4, "body": "x"}, "after line"),
                       ({"path": "k.py", "line": 10, "body": "x"}, "outside the patch"),
                       ({"path": "k.py", "line": 23, "side": "LEFT", "body": "x"}, "outside the patch"),
                       ({"path": "k.py", "line": 3, "start_line": 10, "body": "x"}, "outside the patch"),
                       ({"path": "k.py", "line": 22, "start_line": 3, "start_side": "LEFT", "side": "RIGHT", "body": "x"},
                        "crosses hunks")):
            r = self.preview([c], files=FILES2)
            self.assertEqual(r.returncode, 2, f"{c}: {r.stdout}{r.stderr}")
            self.assertIn(why, r.stderr)
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)

    def test_submit_refuses_a_bad_anchor_and_never_posts(self):
        req = self.tmp / "req.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": "", "comments": [{"path": "k.py", "line": 10, "body": "x"}]}))
        env = self.env(FILES2)
        r = subprocess.run(["bash", str(SUBMIT), "submit", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", str(req), "--confirm", "0" * 64], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)  # exit 2 = request refused, per the header table
        self.assertIn("outside the file's patch", r.stderr)
        self.assertNotIn("POST", self.log.read_text())

    def test_preview_shows_start_line(self):
        r = self.preview([{"path": "k.py", "line": 4, "start_line": 2, "body": "x"}], files=FILES2)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("  - k.py:2[RIGHT]-4 [RIGHT]\n", r.stdout)

    def request_env(self, comments, body=""):
        req = self.tmp / "req.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": body, "comments": comments}))
        return req

    def test_a_real_control_character_and_a_typed_escape_preview_differently(self):
        real = "evil\r      benign \x1b[8mhidden"
        typed = "evil\\r      benign \\x1b[8mhidden"
        a = self.preview([{"path": "k.py", "line": 4, "body": real}], files=FILES2)
        b = self.preview([{"path": "k.py", "line": 4, "body": typed}], files=FILES2)
        self.assertEqual((a.returncode, b.returncode), (0, 0), a.stderr + b.stderr)
        self.assertIn("      evil\\r      benign \\x1b[8mhidden\n", a.stdout)       # real CR, ESC: one backslash
        self.assertNotIn("\r", a.stdout)
        self.assertNotIn("\x1b", a.stdout)
        self.assertIn("note: control characters shown escaped: 2", a.stdout)
        self.assertIn("note: control characters shown escaped in this preview: 2", a.stdout)
        self.assertNotIn("shown escaped", b.stdout)
        self.assertIn("      " + typed + "\n", b.stdout)  # typed text prints byte for byte
        self.assertNotEqual(a.stdout.split("-- body --")[0], b.stdout.split("-- body --")[0])

    def test_a_typed_backslash_next_to_a_real_control_character_is_doubled(self):
        r = self.preview([{"path": "k.py", "line": 4, "body": "a\\r then real\rend"}], files=FILES2)
        self.assertIn("      a\\\\r then real\\rend\n", r.stdout)
        self.assertIn("shown escaped: 1", r.stdout)

    def test_the_body_is_escaped_and_noted_too_and_the_payload_is_unchanged(self):
        req = self.request_env([{"path": "k.py", "line": 4, "body": "x"}], body="b\rc")
        env = self.env(FILES2)
        base = [str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD, "--request", str(req)]
        r = subprocess.run(["bash", *base], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("b\\rc\n", r.stdout)
        self.assertIn("in the body)", r.stdout)
        digest = next(l.split()[-1] for l in r.stdout.splitlines() if l.startswith("digest:"))
        expect = {"commit_id": HEAD, "event": "COMMENT", "comments": [{"path": "k.py", "line": 4, "side": "RIGHT", "body": "x"}]}
        # the digest is over the posted bytes: with the escaped body replaced by the request's own, it is the same digest
        import hashlib
        marker = "<!-- pr-review:v1 head=%s base=%s by=tester -->" % (HEAD, BASE)
        keyed = {"commit_id": HEAD, "event": "COMMENT", "body": "b\rc\n\n" + marker, "comments": expect["comments"]}
        self.assertEqual(digest, hashlib.sha256(json.dumps(keyed, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest())

    def test_a_file_without_a_patch_is_noted_not_refused(self):
        r = self.preview([{"path": "a.txt", "line": 99, "body": "x"}], files=[{"filename": "a.txt", "status": "added"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("anchors not checked", r.stderr)


if __name__ == "__main__":
    unittest.main()
