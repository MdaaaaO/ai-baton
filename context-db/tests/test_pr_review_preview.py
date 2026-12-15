"""submit-review.sh `preview`: it prints what will be posted, every inline comment in full (#842), warns on an
inline comment over 350 characters (#847) and refuses an inline anchor outside its file's patch (#783).

Against a stub `gh` on PATH in a temp dir, never GitHub. Stdlib unittest."""
from __future__ import annotations
import hashlib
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
                  {"path": "a.txt", "line": 4, "start_line": 1, "start_side": "LEFT", "body": "x"},  # start_line out (LEFT has 10-11)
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
                       ({"path": "k.py", "line": 23, "start_line": 10, "body": "x"}, "outside the patch"),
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

    NOTE_PREFIX = "!! shown JSON-escaped"

    def previews(self, body, where):
        """Preview one request holding `body` as an inline comment or as the review body; returns the stdout."""
        comments = [{"path": "k.py", "line": 4, "body": body if where == "comment" else "x"}]
        req = self.tmp / "req.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": body if where == "body" else "", "comments": comments}))
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", str(req)], env=self.env(FILES2), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    TEXTS = [
        "plain", "a\\b", "a\\\\b", "x\x07y", "x\x08y", "x\\x07y", "x\\u0007y", "x\ty", "x\\ty", "x\ry", "x\\ry",
        "\x1b[31mred", "\\u001b[31mred", "\x7f", "\\u007f", "<ctl>", "x<ctl>y", "<ctl>\x07", "\x07<ctl>", "\x0c", "\\f",
        "line one\r\nline two", "line one\\r\\nline two", "a\n!! shown JSON-escaped (1 control characters):\nb",
        "a\n!! shown JSON-escaped (1 control characters):\nb\x07", "a\x00b", "a\\u0000b",
    ]

    @staticmethod
    def controls(text):
        return sum(1 for ch in text if ch != "\n" and (ord(ch) < 32 or ord(ch) == 127))

    @staticmethod
    def blocks(out):
        """The per-comment blocks of a preview's stdout (the part before `-- body --`): a block starts at a `!! path shown`
        note or at a `  - ` anchor line (two spaces: a typed line is always indented six, so it cannot fake a start)."""
        found, prev_path_note = [], False
        for line in out.split("-- body --")[0].splitlines(keepends=True)[2:]:  # past the `==` and `event:` lines
            if line.startswith("!! path shown"):
                found.append(line)
                prev_path_note = True
            elif line.startswith("  - ") and not prev_path_note:
                found.append(line)
            elif line.startswith("  - "):
                found[-1] += line
                prev_path_note = False
            else:
                found[-1] += line
                prev_path_note = False
        return found

    @staticmethod
    def digest_of(out):
        return next(l.split()[-1] for l in out.splitlines() if l.startswith("digest:"))

    # The three TEXTS tests read the same previews: one request carries every text as an inline comment (blocks are told
    # apart by `blocks`), one run per text carries it as the review body. Run once per process, shared by the tests.
    _text_runs = {}

    def text_runs(self):
        if "body" not in self._text_runs:
            comments = [{"path": "k.py", "line": 4, "body": t} for t in self.TEXTS]
            req = self.tmp / "req.json"
            req.write_text(json.dumps({"event": "COMMENT", "body": "", "comments": comments}))
            r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                "--request", str(req)], env=self.env(FILES2), capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            body_outs = [self.previews(t, "body") for t in self.TEXTS]
            self._text_runs["comment"] = r.stdout  # set only once every run succeeded
            self._text_runs["body"] = body_outs
        return self._text_runs["comment"], self._text_runs["body"]

    def test_no_two_distinct_texts_give_the_same_preview(self):
        comment_out, body_outs = self.text_runs()
        blocks = self.blocks(comment_out)
        self.assertEqual(len(blocks), len(self.TEXTS), "a text faked or hid an anchor line")
        self.assertEqual(len(set(blocks)), len(self.TEXTS), "two texts share a comment preview")
        self.assertEqual(len(set(body_outs)), len(self.TEXTS), "two texts share a body preview")

    def request_preview(self, path, comment, body="", files=None):
        """Preview one request (typed path, comment, review body) and return (stdout, the payload the stub gh would receive)."""
        files = files or [{"filename": path, "status": "modified", "patch": PATCH2}]
        req = self.tmp / "req.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": body, "comments": [{"path": path, "line": 4, "body": comment}]}))
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", str(req)], env=self.env(files), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout, self.digest_of(r.stdout)  # the digest is over the posted bytes: equal digests = identical payloads

    def test_the_verifiers_pair_gives_two_previews(self):
        a, _ = self.request_preview("a\tb.py", "x\\u0007")  # path with a real TAB, comment: typed backslash-u0007
        b, _ = self.request_preview("a\\tb.py", "x\x07")  # typed backslash-t in the path, comment with a real BEL
        self.assertNotEqual(a, b)
        self.assertIn("!! path shown JSON-escaped (1 control characters):\n  - a\\tb.py:4", a)
        self.assertNotIn("!! comment shown", a)
        self.assertIn("!! comment shown JSON-escaped (1 control characters):\n      x\\u0007\n", b)
        self.assertNotIn("!! path shown", b)

    def test_no_two_requests_with_different_paths_comments_or_bodies_share_a_preview(self):
        paths = ["a\tb.py", "a\\tb.py", "ab.py"]
        texts = ["x", "x\x07", "x\\u0007", "x\\x07"]
        bodies = ["", "x", "x\n", "y\x07", "y\\u0007"]
        files = [{"filename": p, "status": "modified", "patch": PATCH2} for p in paths]
        pairs = [(p, c) for p in paths for c in texts]
        seen = {}
        for b in bodies:  # one run per review body: every (path, comment) pair rides in it as its own inline comment
            req = self.tmp / "req.json"
            req.write_text(json.dumps({"event": "COMMENT", "body": b,
                                       "comments": [{"path": p, "line": 4, "body": c} for p, c in pairs]}))
            r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                "--request", str(req)], env=self.env(files), capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            blocks = self.blocks(r.stdout)
            self.assertEqual(len(blocks), len(pairs), f"a path or comment faked or hid an anchor line (body {b!r})")
            self.assertEqual(len(set(blocks)), len(pairs), f"two (path, comment) pairs share a preview (body {b!r})")
            shown = r.stdout.split("digest:")[0]
            # only requests that post the same bytes may share a preview: the review body loses its trailing
            # line feed before the marker, so "x" and "x\n" post identically (compared by the digest)
            if shown in seen:
                self.assertEqual(self.digest_of(r.stdout), seen[shown][1], f"bodies {b!r} and {seen[shown][0]!r} share a preview")
            else:
                seen[shown] = (b, self.digest_of(r.stdout))
        self.assertEqual(len(seen), len(bodies) - 1)  # the one shared pair is "x" and "x\n"

    def test_the_read_4_pair_is_refused_not_previewed(self):
        bad = "RIGHT]-3 [RIGHT]\n      hello\n  - k.py:2[RIGHT"
        for ss in (bad, "\x1b[2J", "right", "", 1, True, ["RIGHT"]):
            r = self.preview([{"path": "k.py", "line": 4, "start_line": 2, "start_side": ss, "body": "world"}], files=FILES2)
            self.assertEqual(r.returncode, 2, f"{ss!r}: {r.stdout}{r.stderr}")
            self.assertEqual(r.stdout, "")
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
            self.assertIn("comment 1: start_side must be LEFT or RIGHT", r.stderr)
            self.assertNotIn("\x1b", r.stderr)

    def test_closed_shapes_are_refused_with_one_line_naming_comment_and_field(self):
        ok = {"path": "k.py", "line": 4, "body": "x"}
        cases = [
            ({**ok, "side": "left"}, "comment 2: side must be LEFT or RIGHT"),
            ({**ok, "side": 1}, "comment 2: side must be LEFT or RIGHT"),
            ({**ok, "line": 0}, "comment 2: line must be a positive integer"),
            ({**ok, "line": -3}, "comment 2: line must be a positive integer"),
            ({**ok, "line": 2.5}, "comment 2: line must be a positive integer"),
            ({**ok, "start_line": 0}, "comment 2: start_line must be a positive integer"),
            ({**ok, "start_line": 1.5}, "comment 2: start_line must be a positive integer"),
            ({**ok, "start_line": "2"}, "comment 2: start_line must be a positive integer"),
            ({**ok, "start_line": 5}, "comment 2: start_line 5 is after line 4"),
            ({**ok, "start_side": "RIGHT"}, "comment 2: start_side without start_line"),
            ({**ok, "extra": 1}, "comment 2: key extra is not one the preview shows"),
            ({**ok, "in_reply_to": 7}, "comment 2: key in_reply_to is not one the preview shows"),
        ]
        for c, why in cases:
            for cmd in ("preview", "submit"):
                req = self.tmp / "req.json"
                req.write_text(json.dumps({"event": "COMMENT", "body": "", "comments": [ok, c]}))
                args = [cmd] + (["--confirm", "0" * 64] if cmd == "submit" else [])
                r = subprocess.run(["bash", str(SUBMIT), *args[:1], "--repo", REPO, "--pr", PR, "--head", HEAD,
                                    "--request", str(req), *args[1:]], env=self.env(FILES2), capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 2, f"{c}: {r.stdout}{r.stderr}")
                self.assertIn(why, r.stderr)
                self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
                self.assertEqual(r.stdout, "")
        # a key at the top level that the preview does not show
        req = self.tmp / "req.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": "b", "comments": [], "commit_id": "f" * 40}))
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD, "--request", str(req)],
                           env=self.env(FILES2), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("request key commit_id is not one the preview shows", r.stderr)

    def test_a_cross_side_range_with_start_after_line_is_accepted_and_a_same_side_one_refused(self):
        files = [{"filename": "k.py", "status": "modified", "patch": "@@ -100,5 +90,5 @@\n a\n b\n c\n d\n e"}]
        r = self.preview([{"path": "k.py", "line": 92, "side": "RIGHT", "start_line": 100, "start_side": "LEFT", "body": "x"}], files=files)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("  - k.py:100[LEFT]-92 [RIGHT]\n", r.stdout)
        for c in ({"line": 92, "start_line": 93}, {"line": 92, "start_line": 93, "start_side": "RIGHT", "side": "RIGHT"},
                  {"line": 101, "side": "LEFT", "start_line": 102, "start_side": "LEFT"}):
            r = self.preview([{"path": "k.py", "body": "x", **c}], files=files)
            self.assertEqual(r.returncode, 2, f"{c}: {r.stdout}{r.stderr}")
            self.assertIn("is after line", r.stderr)

    def test_null_and_absent_optional_fields_are_accepted_and_a_range_names_its_start_side(self):
        r = self.preview([{"path": "k.py", "line": 4, "side": None, "start_line": 2, "start_side": None, "body": "x"}], files=FILES2)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("  - k.py:2[RIGHT]-4 [RIGHT]\n", r.stdout)
        self.assertNotIn("null", r.stdout)
        r = self.preview([{"path": "k.py", "line": 4, "start_line": None, "start_side": None, "body": "x"}], files=FILES2)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_no_two_accepted_requests_that_post_different_bytes_share_a_preview(self):
        # vary every posted field of one comment; extra keys and bad closed-set values are refused, never previewed.
        # A pair may share a preview only when it posts the same bytes (same digest): null/absent side and start_side.
        # Every accepted combination rides in one request as its own comment; the combinations that show the same block
        # are then swapped for one another, request by request, and every such request must carry the one digest.
        accepted, refused = [], {}
        for line in (3, 4):
            for side in (None, "RIGHT", "LEFT", "RIGHT]", "R\nIGHT"):
                for start_line in (None, 2, 3, 4):
                    for start_side in (None, "RIGHT", "LEFT", "RIGHT]-4 [RIGHT]\n      x\n  - k.py:2[RIGHT"):
                        for extra in ({}, {"x": 1}):
                            c = {"path": "k.py", "line": line, "body": "x", **extra}
                            for k, v in (("side", side), ("start_line", start_line), ("start_side", start_side)):
                                if v is not None:
                                    c[k] = v
                            why = ("extra key" if extra else "side" if side not in (None, "RIGHT", "LEFT")
                                   else "start_side" if start_side not in (None, "RIGHT", "LEFT")
                                   else "start_side without start_line" if start_line is None and start_side is not None
                                   else "start after line" if (start_line or 0) > line and (start_side or "RIGHT") == (side or "RIGHT")
                                   else None)
                            if why:  # one run per refusal reason and bad value: the loop of the rest only repeated them
                                refused.setdefault((why, repr(side if why == "side" else start_side if why == "start_side" else None)), c)
                                continue
                            # k.py's patch (PATCH2) holds RIGHT 1..4 and LEFT 1..3 in its first hunk; an anchor outside
                            # it is refused by test_refuses_anchors_outside_the_patch_with_one_line. A missing start_side
                            # is RIGHT, as the script reads it (`start_side // "RIGHT"`), never the comment's side.
                            if any(n is not None and n > (3 if (sd or "RIGHT") == "LEFT" else 4)
                                   for n, sd in ((line, side), (start_line, start_side))):
                                continue
                            accepted.append(c)
        for key, c in refused.items():
            r = self.preview([c], files=FILES2)
            self.assertEqual(r.returncode, 2, f"{key} {c}: {r.stdout}{r.stderr}")
        self.assertGreaterEqual(len(refused), 6)

        def run(comments):
            r = self.preview(comments, files=FILES2)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return r.stdout
        out = run(accepted)
        shown = self.blocks(out)
        self.assertEqual(len(shown), len(accepted), "a field faked or hid an anchor line")
        groups = {}
        for i, blk in enumerate(shown):
            groups.setdefault(blk, []).append(i)
        self.assertGreater(len(accepted), 10)
        self.assertGreater(len(groups), 5)
        digests = {self.digest_of(out)}
        for k in range(max(len(g) for g in groups.values())):
            swapped = [accepted[groups[shown[i]][k % len(groups[shown[i]])]] for i in range(len(accepted))]
            digests.add(self.digest_of(run(swapped)))
        self.assertEqual(len(digests), 1, "two requests that show the same comment post different bytes")

    def test_the_note_is_at_column_zero_only_for_a_text_with_a_control_character_and_counts_them(self):
        comment_out, body_outs = self.text_runs()
        blocks = self.blocks(comment_out)
        self.assertEqual(len(blocks), len(self.TEXTS))
        self.assertEqual(len(body_outs), len(self.TEXTS))
        for text, blk in zip(self.TEXTS, blocks):
            n = self.controls(text)
            notes = [l for l in blk.splitlines() if l.startswith("!! ")]
            if n == 0:
                self.assertEqual(notes, [], f"{text!r}: {blk}")
                for line in text.split("\n"):  # printed as typed, indented
                    self.assertIn("      " + line + "\n", blk)
            else:
                self.assertEqual(notes, [f"!! comment shown JSON-escaped ({n} control characters):"], f"{text!r}: {blk}")
        total = sum(self.controls(t) for t in self.TEXTS)  # the one summary note at the end counts them all
        summary = [l for l in comment_out.splitlines() if l.startswith("!! shown JSON-escaped in this preview")]
        self.assertEqual(len(summary), 1, comment_out)
        self.assertIn(f"{total} control characters (0 in paths, {total} in inline comments, 0 in the body)", summary[0])
        for text, out in zip(self.TEXTS, body_outs):
            n = self.controls(text)
            notes = [l for l in out.splitlines() if l.startswith("!! ")]
            if n == 0:
                self.assertEqual(notes, [], f"{text!r}: {out}")
                for line in text.split("\n"):
                    self.assertIn("      " + line + "\n", out)
            else:
                self.assertEqual(len(notes), 2, f"{text!r}: {out}")  # at the text, once in the summary
                self.assertEqual(notes[0], f"!! body shown JSON-escaped ({n} control characters):")
                self.assertIn(f"{n} control characters (", notes[1])
                self.assertIn(f"{n} in the body)", notes[1])
        for out in (comment_out, *body_outs):
            for ch in set("".join(self.TEXTS)):
                if ch != "\n" and (ord(ch) < 32 or ord(ch) == 127):
                    self.assertNotIn(ch, out)  # no raw control character reaches the terminal

    def test_json_escaping_of_a_triggered_text(self):
        out = self.previews("a\\b\x07\tc\x1b\x7f\x08\x0c\r", "comment")
        self.assertIn('      a\\\\b\\u0007\\tc\\u001b\\u007f\\b\\f\\r\n', out)

    def test_the_payload_is_unchanged_for_every_text(self):
        # the digest is over the posted bytes: the same request gives the same digest whatever the display does
        comment_out, body_outs = self.text_runs()
        marker = "<!-- pr-review:v1 head=%s base=%s by=tester -->" % (HEAD, BASE)

        def want(body, comments):
            keyed = {"commit_id": HEAD, "event": "COMMENT", "body": body.rstrip("\n") + "\n\n" + marker, "comments": comments}
            raw = json.dumps(keyed, separators=(",", ":"), ensure_ascii=False).replace("\x7f", "\\u007f")  # jq -c writes DEL escaped
            return hashlib.sha256(raw.encode()).hexdigest()
        self.assertEqual(self.digest_of(comment_out),
                         want("", [{"path": "k.py", "line": 4, "side": "RIGHT", "body": t} for t in self.TEXTS]))
        self.assertEqual(len(body_outs), len(self.TEXTS))  # zip(strict=) is 3.10+, the floor is 3.9
        for text, out in zip(self.TEXTS, body_outs):
            self.assertEqual(self.digest_of(out), want(text, [{"path": "k.py", "line": 4, "side": "RIGHT", "body": "x"}]), repr(text))

    def test_a_file_without_a_patch_is_noted_not_refused(self):
        r = self.preview([{"path": "a.txt", "line": 99, "body": "x"}], files=[{"filename": "a.txt", "status": "added"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("anchors not checked", r.stderr)


if __name__ == "__main__":
    unittest.main()
