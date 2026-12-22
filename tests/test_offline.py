"""Offline unit tests (no API keys needed):  python -m unittest discover -s tests -v"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import captions, deliver, prompts, timeline  # noqa: E402
from pipeline.config import load_config  # noqa: E402
from pipeline.story import load_iconography, validate_script  # noqa: E402
from pipeline.topics import load_bank, pick_topic  # noqa: E402

CFG = load_config()
FIXTURE = json.loads((ROOT / "tests/fixtures/sample_script.json").read_text(encoding="utf-8"))


class TopicTests(unittest.TestCase):
    def test_bank_is_valid_and_gita_verses_present(self):
        bank = load_bank()
        self.assertGreater(len(bank), 80)
        for t in bank:
            if t["deity"] == "gita":
                self.assertTrue(t.get("verse"), t["id"])
                self.assertIn("॥", t["verse"], t["id"])

    def test_weekday_theme_and_no_repeats_for_a_month(self):
        history: list[dict] = []
        start = date(2027, 1, 4)  # a Monday
        bank = load_bank()
        for k in range(35):
            day = start + timedelta(days=k)
            with mock.patch("pipeline.topics.load_bank", return_value=bank):
                t = pick_topic(CFG, day, history)
            weekday = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"][day.weekday()]
            self.assertIn(t["deity"], CFG["themes"][weekday])
            history.append({"date": day.isoformat(), "topic_id": t["id"], "deity": t["deity"]})
        ids = [h["topic_id"] for h in history]
        self.assertEqual(len(ids), len(set(ids)), "a topic repeated within 5 weeks")

    def test_no_story_repeats_until_whole_bank_is_told(self):
        bank = load_bank()
        history: list[dict] = []
        with mock.patch("pipeline.topics.load_bank", return_value=bank):
            for k in range(len(bank)):
                day = date(2027, 1, 4) + timedelta(days=k)
                t = pick_topic(CFG, day, history)
                history.append({"date": day.isoformat(), "topic_id": t["id"], "deity": t["deity"]})
        self.assertEqual(len({h["topic_id"] for h in history}), len(bank))

    def test_three_a_day_stays_on_theme_without_repeats_for_six_months(self):
        bank = load_bank()
        weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        history: list[dict] = []
        with mock.patch("pipeline.topics.load_bank", return_value=bank), \
                mock.patch("pipeline.topics.load_overrides", return_value={}):
            for k in range(183):
                day = date(2027, 1, 4) + timedelta(days=k)
                for _slot in range(3):
                    t = pick_topic(CFG, day, history)
                    self.assertIn(t["deity"], CFG["themes"][weekdays[day.weekday()]], f"{day} slot {_slot}: {t['id']}")
                    history.append({"date": day.isoformat(), "topic_id": t["id"], "deity": t["deity"]})
        ids = [h["topic_id"] for h in history]
        self.assertEqual(len(ids), len(set(ids)), "a story repeated within six months at three videos a day")

    def test_every_story_has_a_detailed_brief(self):
        for t in load_bank():
            self.assertGreaterEqual(len(t.get("notes") or ""), 120, t["id"])
            self.assertNotIn("आत्महत्या", t.get("notes", ""), t["id"])

    def test_gita_verses_are_clean_and_match_their_reference(self):
        import re
        for t in load_bank():
            if t["deity"] != "gita":
                continue
            verse = t["verse"]
            self.assertTrue(verse.endswith("॥"), t["id"])
            self.assertIn("।", verse, t["id"])
            self.assertIsNone(re.search(r"[0-9A-Za-z]", verse), t["id"])
            self.assertNotIn("\u093c", verse, f"{t['id']}: nukta in a Sanskrit verse")
            self.assertIsNone(re.search("\u094d[\u093e-\u094c]", verse), f"{t['id']}: virama followed by a matra")
            self.assertEqual(t["id"], "gita-" + t["verse_ref"].replace(".", "-"), t["id"])

    def test_forced_topic(self):
        self.assertEqual(pick_topic(CFG, date(2027, 1, 1), [], topic_id="gita-2-47")["id"], "gita-2-47")


class ScriptChecks(unittest.TestCase):
    def test_fixture_passes_format_checks(self):
        topic = {"id": "hanuman-bal-surya", "deity": "hanuman"}
        problems = validate_script(json.loads(json.dumps(FIXTURE)), topic, CFG, load_iconography())
        self.assertEqual(problems, [])

    def test_wrong_shloka_is_caught(self):
        s = json.loads(json.dumps(FIXTURE))
        s["scenes"][2]["shloka"] = "कर्मण्येवाधिकारस्ते मा फलेषु कदाचन।"  # only half the verse
        topic = {"id": "gita-2-47", "deity": "gita",
                 "verse": "कर्मण्येवाधिकारस्ते मा फलेषु कदाचन। मा कर्मफलहेतुर्भूर्मा ते सङ्गोऽस्त्वकर्मणि॥"}
        problems = validate_script(s, topic, CFG, load_iconography())
        self.assertTrue(any("shloka" in p for p in problems))

    def test_registry_description_enforced(self):
        s = json.loads(json.dumps(FIXTURE))
        validate_script(s, {"id": "x", "deity": "hanuman"}, CFG, load_iconography())
        bal = next(c for c in s["characters"] if c["id"] == "bal_hanuman")
        self.assertIn("vanara", bal["description"])

    def test_schemas_are_strict(self):
        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertFalse(node.get("additionalProperties", True))
                    self.assertEqual(set(node["required"]), set(node["properties"]))
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        for schema in (prompts.SCRIPT_SCHEMA, prompts.REVIEW_SCHEMA, prompts.VISUAL_QA_SCHEMA):
            walk(schema)


class EditTests(unittest.TestCase):
    def test_timeline_offsets_line_up(self):
        tm = timeline.plan(CFG, [5.0, 6.2, 4.1])
        T = CFG["video"]["transition_seconds"]
        for a, b in zip(tm, tm[1:]):
            self.assertAlmostEqual(a.start + a.duration, b.start, places=2)
            self.assertAlmostEqual(a.clip_length, a.duration + T, places=2)
            self.assertGreater(b.speech_start, b.start)
        self.assertAlmostEqual(tm[-1].clip_length, tm[-1].duration)

    def test_caption_chunks(self):
        chunks = captions.chunk_words("पवनपुत्र ने एक ही छलांग लगाई, और हवा को चीरते हुए सूर्य की ओर उड़ चले।", 4)
        self.assertTrue(all(len(c.split()) <= 5 for c in chunks))
        self.assertEqual(" ".join(chunks).split(), "पवनपुत्र ने एक ही छलांग लगाई, और हवा को चीरते हुए सूर्य की ओर उड़ चले।".split())


class WhatsAppTests(unittest.TestCase):
    def test_template_payload(self):
        env = {"WHATSAPP_TOKEN": "t", "WHATSAPP_PHONE_NUMBER_ID": "123", "WHATSAPP_TO": "+91 98765 43210"}
        with mock.patch.dict("os.environ", env), mock.patch("pipeline.deliver.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"messages": [{"id": "wamid.X"}]}
            wa = deliver.WhatsApp(CFG)
            params = deliver.body_params(CFG, {"youtube_title": "शीर्षक #shorts",
                                               "caption": "पहली पंक्ति\nदूसरी पंक्ति", "hashtags": ["HanumanJi", "#Bhakti"],
                                               "hd_url": "https://x/y.mp4"})
            wa.send_template("MEDIA1", params)
            body = post.call_args.kwargs["json"]
        self.assertEqual(body["to"], "919876543210")
        self.assertEqual(body["template"]["name"], CFG["whatsapp"]["template_name"])
        header = body["template"]["components"][0]["parameters"][0]
        self.assertEqual(header, {"type": "video", "video": {"id": "MEDIA1"}})
        texts = [p["text"] for p in body["template"]["components"][1]["parameters"]]
        self.assertEqual(len(texts), len(CFG["whatsapp"]["body_params"]))
        self.assertTrue(all("\n" not in t for t in texts))
        self.assertIn("#HanumanJi #Bhakti", texts[1])


try:
    import httpx
    from google import genai
    from google.genai import types as gtypes
    HAVE_GENAI = True
except ImportError:  # pragma: no cover
    HAVE_GENAI = False


def _gemini_reply(obj: dict | str, finish: str = "STOP") -> dict:
    text = obj if isinstance(obj, str) else json.dumps(obj)
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": finish}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10, "thoughtsTokenCount": 5}}


def _quota_error(kind: str) -> dict:
    return {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded",
                      "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                   "violations": [{"quotaId": f"GenerateRequests{kind}PerProjectPerModel-FreeTier"}]},
                                  {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "2s"}]}}


class _Completed:
    pass


class _Queued:
    pass


class _HTTPError(Exception):
    def __init__(self, code: int, message: str = "error"):
        super().__init__(message)
        self.status_code, self.message = code, message


class _FakeFal:
    """Stands in for the fal_client module: records submits; each handle replays scripted status answers."""
    Completed = _Completed

    def __init__(self, statuses: list, result=None, submit_error: Exception | None = None):
        self.statuses, self.result, self.submit_error = statuses, result, submit_error
        self.submits, self.cancelled = 0, False

    def submit(self, model, arguments):
        self.submits += 1
        if self.submit_error:
            raise self.submit_error
        fake = self

        class Handle:
            request_id = "req-123"

            def status(self):
                item = fake.statuses.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item()

            def get(self):
                return fake.result

            def cancel(self):
                fake.cancelled = True

        return Handle()


class FalTests(unittest.TestCase):
    """fal bills every submitted job: a job must be submitted once, never re-sent on network trouble."""

    def make(self, fake):
        from pipeline.visuals import Fal

        f = Fal.__new__(Fal)
        f.fc, f._uploads, f.spend = fake, {}, 0.0
        import threading
        f._lock = threading.Lock()
        return f

    def test_waits_through_network_errors_without_resubmitting(self):
        fake = _FakeFal([_Queued, OSError("connection reset"), _HTTPError(503), _Completed],
                        result={"images": [{"url": "u"}], "usage": {"cost": 0.083}})
        fal = self.make(fake)
        with mock.patch("pipeline.visuals.time.sleep"):
            res = fal.run("google/nano-banana-3", {"prompt": "p"}, cost=0.12)
        self.assertEqual(res["images"][0]["url"], "u")
        self.assertEqual(fake.submits, 1)
        self.assertAlmostEqual(fal.spend, 0.083)  # real cost from fal's reply, not the estimate

    def test_no_credit_stops_without_retry(self):
        from pipeline.visuals import FalAccountError

        fake = _FakeFal([], submit_error=_HTTPError(403, "User is locked. Reason: Exhausted balance."))
        with self.assertRaises(FalAccountError) as ctx:
            self.make(fake).run("kling/v4/image-to-video", {}, cost=1.0)
        self.assertEqual(fake.submits, 1)
        self.assertIn("usage-billing/credits", str(ctx.exception))

    def test_refused_upload_means_no_credit_not_a_glitch(self):
        """With no credit, fal refuses the upload of a reference picture (a plain httpx 403) before any job is
        sent. That must raise FalAccountError at once, so the video switches to the free route instead of
        retrying and then dropping the characters from the scene."""
        from pipeline.visuals import FalAccountError

        class _Resp:
            status_code = 403

        class _HttpxError(Exception):  # shaped like httpx.HTTPStatusError: the code is on .response
            response = _Resp()

        calls = []

        class _Uploads:
            def upload_file(self, path, **kw):
                calls.append(path)
                raise _HttpxError("Client error '403 Forbidden' for url 'https://rest.fal.ai/storage/auth/token'")

        tmp = Path(tempfile.mkdtemp()) / "ref.jpg"
        tmp.write_bytes(b"x")
        with mock.patch("pipeline.media.time.sleep") as sleep, self.assertRaises(FalAccountError):
            self.make(_Uploads()).upload(tmp)
        self.assertEqual(len(calls), 1)
        sleep.assert_not_called()

    def test_timeout_cancels_instead_of_resubmitting(self):
        fake = _FakeFal([_Queued] * 50)
        fal = self.make(fake)
        with mock.patch("pipeline.visuals.time.sleep"), \
             mock.patch("pipeline.visuals.time.monotonic", side_effect=[0.0] + [10.0] * 3 + [9999.0] * 50):
            with self.assertRaises(TimeoutError):
                fal.run("kling/v4/image-to-video", {}, timeout=60, cost=1.0)
        self.assertEqual(fake.submits, 1)
        self.assertTrue(fake.cancelled)
        self.assertEqual(fal.spend, 0.0)

    def test_empty_env_placeholder_does_not_hide_real_value(self):
        import tempfile

        from pipeline.config import load_dotenv

        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {}, clear=True):
            p = Path(d) / ".env"
            p.write_text("X_KEY=\nOTHER=1\nX_KEY='real'\n", encoding="utf-8")
            load_dotenv(p)
            import os
            self.assertEqual(os.environ["X_KEY"], "real")


def _png_b64(size=(64, 112)) -> str:
    import base64
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 120, 40)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


class FreeRouteTests(unittest.TestCase):
    """Rule: fal.ai when usable, otherwise the free route (Cloudflare images + camera motion)."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def cloudflare(self):
        from pipeline.visuals import Cloudflare
        return Cloudflare(json.loads(json.dumps(CFG)), "acct", "tok")

    def test_cloudflare_request_and_reply(self):
        from PIL import Image
        ref = self.dir / "ref.jpg"
        Image.new("RGB", (1080, 1920)).save(ref)
        reply = mock.Mock(status_code=200, headers={"content-type": "application/json"}, text="{}")
        reply.json.return_value = {"success": True, "result": {"image": _png_b64()}}
        with mock.patch("pipeline.visuals.requests.post", return_value=reply) as post:
            out = self.cloudflare().image("Hanuman ji " * 400, self.dir / "o.jpg", [ref])
        kw = post.call_args.kwargs
        self.assertIn("/ai/run/@cf/black-forest-labs/flux-2-klein-4b", post.call_args.args[0])
        self.assertEqual(kw["headers"], {"Authorization": "Bearer tok"})
        form = kw["files"]
        self.assertLessEqual(len(form["prompt"][1]), 2000)
        self.assertEqual((form["width"][1], form["height"][1]), ("864", "1536"))
        with Image.open(__import__("io").BytesIO(form["input_image_0"][1])) as im:
            self.assertLess(max(im.size), 512)  # FLUX.2 klein needs references under 512x512
        with Image.open(out) as im:
            self.assertEqual(im.format, "JPEG")

    def test_cloudflare_daily_allowance_used_up(self):
        from pipeline.visuals import VisualsUnavailable
        reply = mock.Mock(status_code=429, headers={"content-type": "application/json"},
                          text='{"errors":[{"code":4006,"message":"daily free allocation of 10,000 neurons"}]}')
        with mock.patch("pipeline.visuals.requests.post", return_value=reply):
            with self.assertRaises(VisualsUnavailable):
                self.cloudflare().image("p", self.dir / "o.jpg")

    def test_fal_out_of_credit_switches_to_free_route(self):
        from PIL import Image

        from pipeline.visuals import FalAccountError, Visuals
        fal = mock.Mock()
        fal.run.side_effect = FalAccountError("no credit")
        free = mock.Mock()
        free.image.side_effect = lambda prompt, out, refs=None: Image.new("RGB", (8, 8)).save(out, "JPEG")
        vis = Visuals(json.loads(json.dumps(CFG)), None, fal, self.dir)
        vis.free = free
        route = vis._gen("prompt", self.dir / "a.jpg")
        self.assertEqual(route, "free")
        self.assertFalse(vis.fal_ok)
        fal.run.reset_mock()
        self.assertEqual(vis._gen("prompt", self.dir / "b.jpg"), "free")
        fal.run.assert_not_called()  # fal is not tried again in the same run
        clips = vis.animate({"characters": [], "scenes": [{}, {}]}, [self.dir / "a.jpg"] * 2, [4.0, 4.0])
        self.assertEqual(clips, [None, None])  # camera motion instead of AI animation

    def test_free_prompt_drops_avoid_list_and_leads_with_subject(self):
        from pipeline import prompts
        from pipeline.visuals import Visuals
        vis = Visuals(json.loads(json.dumps(CFG)), None, None, self.dir)
        ch = {"id": "hanuman", "name": "Hanuman ji", "description": "Lord Hanuman with golden-orange fur."}
        p = vis._free_prompt(prompts.character_ref_prompt(vis.style, ch, vis.avoid) + "\nImportant correction: fix")
        self.assertNotIn("Avoid:", p)  # FLUX has no negative prompt
        self.assertNotIn(vis.style, p)
        self.assertTrue(p.startswith(CFG["images"]["free"]["prompt_prefix"]))
        self.assertIn("golden-orange fur", p)
        self.assertIn("Important correction: fix", p)

    def test_reference_scenes_also_state_key_looks_in_words(self):
        from pipeline import prompts
        rama = {"name": "Shri Rama", "description": "Lord Shri Rama: young prince with dusky blue-green (shyam) "
                "complexion, lotus-like eyes, " + "golden ornaments, " * 30}
        p = prompts.scene_prompt("STYLE", {"visual_prompt": "Rama at dawn"}, [rama], "AVOID", True)
        self.assertIn("reference image 1 shows Shri Rama", p)
        self.assertIn("dusky blue-green (shyam) complexion", p)
        look = prompts.key_look(rama["description"])
        self.assertLessEqual(len(look), 260)
        self.assertFalse(look.endswith(","))

    def test_symbolic_shot_names_nobody_and_gaps_reuse_a_neighbour(self):
        from pipeline import prompts
        from pipeline.visuals import fill_gaps
        p = prompts.symbolic_prompt("STYLE", 11, "AVOID")
        self.assertIn("no people", p)
        self.assertNotIn("Rama", p)
        a, b = Path("a.jpg"), Path("b.jpg")
        self.assertEqual(fill_gaps([a, None, b, None]), [a, a, b, b])
        with self.assertRaises(RuntimeError):
            fill_gaps([None, None])

    def test_identity_close_up_crop(self):
        from pipeline.visuals import head_crop_box
        box = head_crop_box((864, 1536), [100, 400, 200, 600])  # head: 154 px tall, 173 px wide
        left, top, right, bottom = box
        self.assertEqual(right - left, bottom - top)           # square
        self.assertLessEqual(top, 154)                         # starts above the head (room for the crown)
        self.assertGreaterEqual(bottom, 307)                   # reaches below the chin
        self.assertTrue(0 <= left and right <= 864 and bottom <= 1536)
        fb = head_crop_box((864, 1536), None)                  # no box: top of a centred standing figure
        self.assertEqual(fb[1], 30)
        self.assertEqual(fb[2] - fb[0], 552)

    def _vis_with_refs(self):
        from pipeline.visuals import Visuals
        vis = Visuals(json.loads(json.dumps(CFG)), None, None, self.dir)
        chars = {c: {"id": c, "name": c.title(), "description": "d"} for c in ("rama", "hanuman", "sita")}
        refs = {c: self.dir / f"{c}.jpg" for c in chars}
        vis.id_refs = {c: self.dir / f"{c}_id.jpg" for c in chars}
        return vis, chars, refs

    def test_scene_refs_put_identity_first_and_respect_attire_changes(self):
        vis, chars, refs = self._vis_with_refs()  # no fal: the free model takes 4 references
        paths, labels, qa = vis._scene_refs(["rama", "hanuman"], chars, refs)
        self.assertEqual([x.name for x in paths], ["rama_id.jpg", "hanuman_id.jpg", "rama.jpg", "hanuman.jpg"])
        self.assertIn("close-up", labels[0])
        self.assertEqual([x.name for x, _ in qa], ["rama_id.jpg", "hanuman_id.jpg"])
        paths, _, _ = vis._scene_refs(["rama", "hanuman"], chars, refs, {"rama"})  # Rama in exile clothes
        self.assertEqual([x.name for x in paths], ["rama_id.jpg", "hanuman_id.jpg", "hanuman.jpg"])
        paths, _, _ = vis._scene_refs(["rama", "hanuman", "sita"], chars, refs)
        self.assertEqual(len(paths), 4)                        # 3 close-ups + 1 full figure

    def test_attire_change_reaches_prompt_and_checker(self):
        from pipeline import prompts
        chars = [{"id": "rama", "name": "Shri Rama", "description": "blue"}]
        scene = {"visual_prompt": "Rama in the forest", "attire_changes": [{"id": "rama", "attire": "simple bark-cloth"}]}
        p = prompts.scene_prompt("STYLE", scene, chars, "AVOID", True)
        self.assertIn("Shri Rama wears simple bark-cloth", p)
        note = prompts.attire_note(scene, chars)
        q = prompts.image_qa_user("shot", chars, ["Shri Rama reference"], note)
        self.assertIn("Listed attire change: Attire in this scene: Shri Rama wears simple bark-cloth", q)
        self.assertEqual(prompts.attire_note({"visual_prompt": "x"}, chars), "")  # old scripts: no field

    def test_saved_free_look_is_reused_and_never_redrawn_for_free(self):
        from PIL import Image

        import pipeline.visuals as pv
        char_dir = self.dir / "assets_chars"
        char_dir.mkdir()
        Image.new("RGB", (64, 112)).save(char_dir / "rama.jpg")
        (char_dir / "looks.json").write_text(json.dumps({"rama": {"made_by": "free", "sha256": pv._sha(char_dir / "rama.jpg")}}))
        script = {"characters": [{"id": "rama", "name": "Rama", "description": "d"}],
                  "scenes": [{"characters": ["rama"], "visual_prompt": "v"}]}
        fal = mock.Mock()
        fal.run.side_effect = pv.FalAccountError("no credit")
        free = mock.Mock()
        with mock.patch.object(pv, "CHAR_DIR", char_dir), mock.patch.object(pv, "LOOKS_FILE", char_dir / "looks.json"), \
             mock.patch("pipeline.visuals.load_iconography", return_value={}):
            vis = pv.Visuals(json.loads(json.dumps(CFG)), None, fal, self.dir)
            vis.free = free
            refs = vis.character_refs(script)
        self.assertEqual(refs["rama"], char_dir / "rama.jpg")   # the same look as before
        free.image.assert_not_called()                          # fal down: no free redraw of a saved look
        fal.run.assert_called()                                 # the fal re-render was attempted first
        self.assertEqual(json.loads((char_dir / "looks.json").read_text())["rama"]["made_by"], "free")
        self.assertTrue((self.dir / "characters" / "rama_id.jpg").exists())

    def test_picture_placed_by_hand_is_used_and_never_replaced(self):
        from PIL import Image

        import pipeline.visuals as pv
        char_dir = self.dir / "assets_chars"
        char_dir.mkdir()
        Image.new("RGB", (40, 60), (0, 90, 200)).save(char_dir / "Rama.jpg", "PNG")  # wrong case, PNG inside
        Image.new("RGB", (40, 60)).save(char_dir / "hanuman.jpg")
        # hanuman.jpg was saved by the pipeline from the free route, then replaced by hand: fingerprint differs
        (char_dir / "looks.json").write_text(json.dumps({"hanuman": {"made_by": "free", "sha256": "0" * 16}}))
        script = {"characters": [{"id": "rama", "name": "Rama", "description": "d"},
                                 {"id": "hanuman", "name": "Hanuman", "description": "d"}],
                  "scenes": [{"characters": ["rama", "hanuman"], "visual_prompt": "v"}]}
        fal = mock.Mock()
        with mock.patch.object(pv, "CHAR_DIR", char_dir), mock.patch.object(pv, "LOOKS_FILE", char_dir / "looks.json"), \
             mock.patch("pipeline.visuals.load_iconography", return_value={}):
            vis = pv.Visuals(json.loads(json.dumps(CFG)), None, fal, self.dir)
            vis.free = mock.Mock()
            refs = vis.character_refs(script)
        self.assertIn("rama.jpg", os.listdir(char_dir))         # renamed to the lower-case id …
        self.assertNotIn("Rama.jpg", os.listdir(char_dir))
        with Image.open(char_dir / "rama.jpg") as im:
            self.assertEqual(im.format, "JPEG")                 # … and really a JPEG now
        self.assertEqual(set(refs), {"rama", "hanuman"})
        fal.run.assert_not_called()                             # user pictures are never re-rendered
        vis.free.image.assert_not_called()

    def test_no_route_available_is_a_clear_error(self):
        from pipeline.visuals import Visuals, VisualsUnavailable
        with mock.patch.dict("os.environ", {}, clear=True):
            vis = Visuals(json.loads(json.dumps(CFG)), None, None, self.dir)
        with self.assertRaises(VisualsUnavailable) as ctx:
            vis._gen("prompt", self.dir / "a.jpg")
        self.assertIn("CLOUDFLARE_ACCOUNT_ID", str(ctx.exception))


class SameDayTests(unittest.TestCase):
    """A second story on a date that already has a finished video."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_start_over_keeps_a_finished_video_and_drops_partial_work(self):
        from pipeline.run import start_over
        day = self.dir / "2026-12-19"
        day.mkdir()
        (day / "final_master.mp4").write_bytes(b"video")
        (day / "topic.json").write_text('{"id": "hanuman-sanjeevani"}')
        start_over(day)
        self.assertFalse(day.exists())
        self.assertEqual((self.dir / "2026-12-19_previous_hanuman-sanjeevani" / "final_master.mp4").read_bytes(), b"video")
        day.mkdir()
        (day / "script.json").write_text("{}")  # unfinished: no video
        start_over(day)
        self.assertFalse(day.exists())

    def test_history_keeps_both_stories_of_one_day(self):
        from pipeline import state
        with mock.patch.object(state, "HISTORY", self.dir / "history.json"):
            state.record_history({"date": "2026-12-19", "topic_id": "a", "deity": "hanuman"})
            state.record_history({"date": "2026-12-19", "topic_id": "a", "deity": "hanuman"})  # re-run
            state.record_history({"date": "2026-12-19", "topic_id": "b", "deity": "gita"})     # second story
            self.assertEqual([h["topic_id"] for h in state.load_history()], ["a", "b"])

    def test_an_older_video_finished_late_does_not_replace_a_newer_queued_one(self):
        from pipeline import deliver
        script = {"title_hi": "t", "youtube_title": "y", "instagram_caption": "c", "hashtags": [], "source_citation": "s"}
        with mock.patch.object(deliver.state, "load_pending", return_value={"date": "2026-12-20", "sent": False}), \
             mock.patch.object(deliver.state, "save_pending") as save, \
             mock.patch.object(deliver, "WhatsApp") as wa, \
             mock.patch.object(deliver.Telegram, "from_env", return_value=None):
            deliver.prepare(json.loads(json.dumps(CFG)), "2026-12-19", script, self.dir / "w.mp4", self.dir / "m.mp4")
        save.assert_not_called()       # tomorrow's queued video stays queued
        wa.assert_not_called()
        self.assertTrue((self.dir / "post.txt").exists())  # the late video still gets its post text

    def test_delivery_without_whatsapp_skips_instead_of_failing(self):
        from pipeline import deliver
        with mock.patch.object(deliver.state, "load_pending",
                               return_value={"date": deliver.now_ist().date().isoformat(), "local_file": "x.mp4"}), \
             mock.patch.object(deliver, "WhatsApp", side_effect=deliver.ConfigError("Missing WHATSAPP_TOKEN")), \
             mock.patch.object(deliver.Telegram, "from_env", return_value=None):
            info = deliver.deliver(json.loads(json.dumps(CFG)), wait=False)
        self.assertFalse(info.get("sent"))


class _Reply:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {"ok": True, "result": {}}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class TelegramTests(unittest.TestCase):
    """Telegram delivery against a fake Bot API: exact file, post text, setup, one app failing."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cfg = json.loads(json.dumps(CFG))
        self.video = self.dir / "final_telegram.mp4"
        self.video.write_bytes(b"\x00" * 1000)

    def tearDown(self):
        self.tmp.cleanup()

    def bot(self, chat="42"):
        from pipeline.telegram import Telegram
        return Telegram(self.cfg, "123:SECRET", chat)

    def test_errors_never_show_the_token_and_say_what_to_do(self):
        import requests
        from pipeline.telegram import TelegramError
        tg = self.bot()
        with mock.patch("pipeline.telegram.time.sleep"), \
             mock.patch("pipeline.telegram.requests.post",
                        side_effect=requests.ConnectionError("https://api.telegram.org/bot123:SECRET/getMe failed")):
            with self.assertRaises(TelegramError) as e:
                tg.call("getMe")
        self.assertNotIn("SECRET", str(e.exception))
        with mock.patch("pipeline.telegram.requests.post",
                        return_value=_Reply(401, {"ok": False, "description": "Unauthorized"})):
            with self.assertRaises(TelegramError) as e:
                tg.call("getMe")
        self.assertIn("TELEGRAM_BOT_TOKEN", str(e.exception))
        with mock.patch("pipeline.telegram.requests.post",
                        return_value=_Reply(400, {"ok": False, "description": "Bad Request: chat not found"})):
            with self.assertRaises(TelegramError) as e:
                tg.call("sendMessage", {"chat_id": "1", "text": "x"})
        self.assertIn("press Start", str(e.exception))

    def test_waits_when_telegram_asks_and_then_succeeds(self):
        replies = [_Reply(429, {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 3}}),
                   _Reply(200, {"ok": True, "result": {"id": 7}})]
        with mock.patch("pipeline.telegram.time.sleep") as sleep, \
             mock.patch("pipeline.telegram.requests.post", side_effect=replies):
            self.assertEqual(self.bot().call("getMe"), {"id": 7})
        sleep.assert_called_once_with(4)

    def test_video_goes_as_the_exact_file_then_the_post_text_in_pieces(self):
        post = "शीर्षक\n" + "\n".join("पंक्ति %d %s" % (i, "क" * 60) for i in range(120))  # > 4096 characters
        info = {"title": "संजीवनी", "date": "2026-12-19", "post_text": post}
        with mock.patch("pipeline.telegram.requests.post", return_value=_Reply()) as p:
            self.bot().send_delivery(info, self.video)
        first = p.call_args_list[0]
        self.assertTrue(first.args[0].endswith("/sendDocument"))
        self.assertEqual(first.kwargs["data"]["disable_content_type_detection"], "true")
        self.assertEqual(first.kwargs["data"]["chat_id"], "42")
        self.assertIn("संजीवनी", first.kwargs["data"]["caption"])
        self.assertIn("document", first.kwargs["files"])
        texts = [c.kwargs["data"]["text"] for c in p.call_args_list[1:]]
        self.assertGreater(len(texts), 1)
        self.assertTrue(all(len(t) <= 4096 for t in texts))
        self.assertEqual("".join(texts).replace("\n", ""), post.replace("\n", ""))

    def test_send_as_video_plays_in_the_chat(self):
        self.cfg["telegram"]["send_as"] = "video"
        with mock.patch("pipeline.telegram.requests.post", return_value=_Reply()) as p:
            self.bot().send_video_file(self.video, "c", {"width": 1080, "height": 1920, "duration": 51.6})
        self.assertTrue(p.call_args.args[0].endswith("/sendVideo"))
        self.assertEqual(p.call_args.kwargs["data"]["duration"], "52")
        self.assertIn("video", p.call_args.kwargs["files"])

    def test_finds_private_chats_only(self):
        from pipeline.telegram import find_private_chats
        updates = [{"message": {"chat": {"id": 5, "type": "private", "first_name": "A"}}},
                   {"message": {"chat": {"id": -9, "type": "group", "title": "G"}}},
                   {"message": {"chat": {"id": 6, "type": "private", "first_name": "B", "last_name": "C"}}},
                   {"message": {"chat": {"id": 5, "type": "private", "first_name": "A"}}}]
        self.assertEqual([c["id"] for c in find_private_chats(updates)], [6, 5])  # newest last
        self.assertEqual(find_private_chats(updates)[0]["name"], "B C")

    def test_setup_saves_the_chat_id_and_sends_a_test(self):
        from pipeline import telegram
        calls = []

        def fake(self_, method, data=None, file=None, timeout=60):
            calls.append((method, data))
            return {"getMe": {"first_name": "Bot", "username": "x_bot"},
                    "getUpdates": [{"message": {"chat": {"id": 42, "type": "private", "first_name": "Me"}}}]
                    }.get(method, {})

        with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:SECRET", "TELEGRAM_CHAT_ID": ""}), \
             mock.patch.object(telegram.Telegram, "call", fake), \
             mock.patch("pipeline.config.set_env_value") as save:
            self.assertEqual(telegram.setup(self.cfg), 0)
        save.assert_called_once_with("TELEGRAM_CHAT_ID", "42")
        self.assertEqual(calls[-1][0], "sendMessage")
        self.assertEqual(calls[-1][1]["chat_id"], "42")
        with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:SECRET", "TELEGRAM_CHAT_ID": ""}), \
             mock.patch.object(telegram.Telegram, "call", lambda *a, **k: [] if a[1] == "getUpdates" else {}):
            self.assertEqual(telegram.setup(self.cfg), 2)  # nobody pressed Start yet
        with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": ""}):
            self.assertEqual(telegram.setup(self.cfg), 2)

    def test_set_env_value_replaces_the_empty_line_and_keeps_the_file_private(self):
        from pipeline.config import set_env_value
        env_file = self.dir / ".env"
        env_file.write_text("A=1\n# TELEGRAM_CHAT_ID=old note\nTELEGRAM_CHAT_ID=\nB=2\n")
        with mock.patch.dict("os.environ", {}):
            set_env_value("TELEGRAM_CHAT_ID", "42", env_file)
            self.assertEqual(os.environ["TELEGRAM_CHAT_ID"], "42")
        self.assertEqual(env_file.read_text(), "A=1\n# TELEGRAM_CHAT_ID=old note\nTELEGRAM_CHAT_ID=42\nB=2\n")
        self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)

    def test_a_master_under_the_limit_is_sent_unchanged(self):
        from pipeline.assemble import telegram_copy
        master = self.dir / "final_master.mp4"
        master.write_bytes(b"m" * 5000)
        out = telegram_copy(self.cfg, master, self.dir)
        self.assertEqual(out.read_bytes(), master.read_bytes())

    def pending(self, **extra):
        info = {"date": deliver.now_ist().date().isoformat(), "title": "t", "post_text": "p",
                "telegram_file": str(self.video), "sent": False}
        info.update(extra)
        return info

    def test_delivery_with_telegram_only(self):
        tg = mock.Mock()
        saved = []
        with mock.patch.object(deliver.state, "load_pending", return_value=self.pending()), \
             mock.patch.object(deliver.state, "save_pending", side_effect=lambda i, **kw: saved.append(dict(i))), \
             mock.patch.object(deliver.Telegram, "from_env", return_value=tg), \
             mock.patch.object(deliver, "WhatsApp", side_effect=deliver.ConfigError("Missing WHATSAPP_TOKEN")):
            info = deliver.deliver(self.cfg, wait=False)
        tg.send_delivery.assert_called_once()
        self.assertEqual(tg.send_delivery.call_args.args[1], self.video)
        self.assertTrue(info["sent"])
        self.assertEqual(saved[-1]["sent_to"], ["telegram"])

    def test_one_app_failing_does_not_stop_the_other_and_a_rerun_retries_only_it(self):
        tg, wa = mock.Mock(), mock.Mock()
        tg.send_delivery.side_effect = RuntimeError("network down")
        info = self.pending(media_id="m1", uploaded_at=deliver.now_ist().isoformat())
        with mock.patch.object(deliver.state, "load_pending", side_effect=lambda **kw: info), \
             mock.patch.object(deliver.state, "save_pending"), \
             mock.patch.object(deliver.Telegram, "from_env", return_value=tg), \
             mock.patch.object(deliver, "WhatsApp", return_value=wa), \
             mock.patch.object(deliver, "body_params", return_value=[]):
            with self.assertRaises(RuntimeError):
                deliver.deliver(self.cfg, wait=False)
            self.assertEqual(info["sent_to"], ["whatsapp"])
            self.assertFalse(info["sent"])
            tg.send_delivery.side_effect = None
            deliver.deliver(self.cfg, wait=False)
        self.assertEqual(wa.send_template.call_count, 1)  # WhatsApp is not sent twice
        self.assertEqual(tg.send_delivery.call_count, 2)
        self.assertTrue(info["sent"])
        self.assertEqual(info["sent_to"], ["telegram", "whatsapp"])

    def test_video_staged_before_telegram_is_built_from_the_master(self):
        master = self.dir / "final_master.mp4"
        master.write_bytes(b"m" * 5000)
        (self.dir / "post.txt").write_text("पोस्ट")
        tg = mock.Mock()
        info = {"date": deliver.now_ist().date().isoformat(), "title": "t", "sent": False,
                "local_file": str(self.dir / "final_whatsapp.mp4")}
        self.video.unlink()
        with mock.patch.object(deliver.state, "load_pending", return_value=info), \
             mock.patch.object(deliver.state, "save_pending"), \
             mock.patch.object(deliver.Telegram, "from_env", return_value=tg), \
             mock.patch.object(deliver, "WhatsApp", side_effect=deliver.ConfigError("x")):
            deliver.deliver(self.cfg, wait=False)
        self.assertEqual(tg.send_delivery.call_args.args[1], self.video)
        self.assertEqual(tg.send_delivery.call_args.args[0]["post_text"], "पोस्ट")


class ArtifactQueueTests(unittest.TestCase):
    """Saved videos on GitHub: the oldest go first so the newest few always fit in the free storage."""

    MB = 1_000_000

    def art(self, i, day, mb, name=None, expired=False):
        return {"id": i, "name": name or f"video-{day}", "size_in_bytes": mb * self.MB,
                "created_at": f"{day}T22:40:00Z", "expired": expired}

    def test_keeps_the_newest_and_deletes_the_oldest_first(self):
        from pipeline.artifact_queue import plan
        arts = [self.art(3, "2026-12-17", 57), self.art(1, "2026-12-15", 57), self.art(2, "2026-12-16", 57),
                self.art(4, "2026-12-18", 57), self.art(5, "2026-12-19", 57)]
        drop, total = plan(arts, 57 * self.MB, keep=5, budget_bytes=400 * self.MB)
        self.assertEqual([a["id"] for a in drop], [1])          # 5 saved + today = 6 > 5: the oldest goes
        self.assertEqual(total, 5 * 57 * self.MB)
        drop, _ = plan(arts, 57 * self.MB, keep=3, budget_bytes=400 * self.MB)
        self.assertEqual([a["id"] for a in drop], [1, 2, 3])

    def test_makes_room_by_size_and_leaves_other_artifacts_alone(self):
        from pipeline.artifact_queue import plan
        arts = [self.art(1, "2026-12-15", 150), self.art(2, "2026-12-16", 150), self.art(3, "2026-12-17", 60),
                self.art(9, "2026-12-14", 1, name="notes-2026-12-14"),
                self.art(8, "2026-12-01", 300, expired=True)]       # expired ones no longer count
        drop, total = plan(arts, 100 * self.MB, keep=10, budget_bytes=400 * self.MB)
        self.assertEqual([a["id"] for a in drop], [1])          # 461 MB > 400: drop the oldest video only
        self.assertEqual(total, 311 * self.MB)
        self.assertEqual(plan([], 57 * self.MB, keep=5, budget_bytes=400 * self.MB), ([], 57 * self.MB))

    def test_lists_every_page_and_deletes_through_the_github_api(self):
        from pipeline import artifact_queue as aq
        page1 = [self.art(100 + i, f"2026-11-{i % 28 + 1:02d}", 1, name=f"notes-{i}") for i in range(100)]
        page2 = [self.art(1, "2026-12-15", 57), self.art(2, "2026-12-19", 57)]
        gets, deletes = [], []

        class R:
            def __init__(self, status, body=None):
                self.status_code, self._b = status, body

            def json(self):
                return self._b

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(self.status_code)

        def get(url, params=None, timeout=None):
            gets.append(params["page"])
            return R(200, {"artifacts": page1 if params["page"] == 1 else page2})

        gh = aq.GitHubArtifacts("t", "me/repo")
        with mock.patch.object(gh.s, "get", side_effect=get), \
             mock.patch.object(gh.s, "delete", side_effect=lambda url, timeout=None: deletes.append(url) or R(204)):
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                f = Path(d) / "final_master.mp4"
                f.write_bytes(b"x" * 10)
                cfg = {"github": {"keep_videos": 2, "storage_mb": 400}}
                dropped = aq.make_room(cfg, [f, Path(d) / "missing.txt"], gh)
        self.assertEqual(gets, [1, 2])
        self.assertEqual([a["id"] for a in dropped], [1])
        self.assertEqual(deletes, ["https://api.github.com/repos/me/repo/actions/artifacts/1"])
        self.assertEqual(gh.s.headers["Authorization"], "Bearer t")

    def test_workflow_may_delete_artifacts_and_never_blocks_delivery_on_backups(self):
        import yaml
        wf = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/daily-video.yml").read_text())
        self.assertEqual(wf["permissions"].get("actions"), "write")
        steps = wf["jobs"]["generate"]["steps"]
        names = [st.get("name", "") for st in steps]
        room = names.index("Make room for the new video (the oldest saved videos are deleted first)")
        self.assertEqual(names[room + 1], "Save the video (download it from the run page)")
        for st in steps:
            if st.get("uses", "").startswith("actions/upload-artifact") or "artifact_queue" in st.get("run", ""):
                self.assertTrue(st.get("continue-on-error"), st["name"])


class PublishSafetyTests(unittest.TestCase):
    """Files that are committed (and public in a public repository) must not reveal secrets or the computer."""

    ROOT = Path(__file__).resolve().parents[1]

    def test_delivery_state_stores_project_relative_paths(self):
        p = self.ROOT / "output" / "2026-12-19" / "final_whatsapp.mp4"
        self.assertEqual(deliver._rel(p), "output/2026-12-19/final_whatsapp.mp4")
        self.assertEqual(deliver._abs("output/2026-12-19/final_whatsapp.mp4"), p)

    def test_committed_state_has_no_computer_paths(self):
        import re
        for f in list((self.ROOT / "state").rglob("*.json")) + [self.ROOT / "assets/characters/looks.json"]:
            if f.exists():
                self.assertNotRegex(f.read_text(encoding="utf-8"), r'"/(Users|home|private|var)/', str(f))

    def test_secrets_and_local_files_are_never_committed(self):
        ignored = (self.ROOT / ".gitignore").read_text().split()
        for rule in (".env", ".env.*", "!.env.example", "output/", ".vscode/"):
            self.assertIn(rule, ignored)
        example = (self.ROOT / ".env.example").read_text()
        for line in example.splitlines():
            if "=" in line and not line.startswith("#"):
                self.assertIn(line.split("=", 1)[1].strip(), ("", "91XXXXXXXXXX"), line)


class SlotTests(unittest.TestCase):
    """Three videos a day: every cron line maps to one job and slot, and each slot is made, then sent, on time."""

    ROOT = Path(__file__).resolve().parents[1]

    def workflow(self):
        import yaml
        wf = yaml.safe_load((self.ROOT / ".github/workflows/daily-video.yml").read_text())
        return wf, wf.get("on") or wf.get(True)  # PyYAML reads the key `on` as True

    @staticmethod
    def ist_minutes(cron: str) -> int:
        minute, hour = (int(x) for x in cron.split()[:2])
        return (hour * 60 + minute + 330) % 1440

    @staticmethod
    def at(hhmm: str, day: str = "2026-12-23"):
        from pipeline.plan import IST
        return datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=IST)

    @staticmethod
    def nothing_made(slot: int):
        return None

    def test_every_cron_line_has_a_job_and_slot(self):
        from pipeline import plan
        _, on = self.workflow()
        crons = [c["cron"] for c in on["schedule"]]
        self.assertEqual(sorted(crons), sorted(list(plan.GENERATE) + list(plan.DELIVER)))
        self.assertEqual(sorted(plan.GENERATE.values()), [1, 2, 3])
        self.assertEqual(sorted(plan.DELIVER.values()), [1, 2, 3])
        self.assertEqual(on["workflow_dispatch"]["inputs"]["slot"]["options"], ["1", "2", "3"])

    def test_make_run_sends_its_own_video_within_the_send_step_time_limit(self):
        """A make run also sends its video at its time, so a late or dropped send run can't hold it back.
        Its send step waits from about when the video is made until the slot time: that must fit the step's limit."""
        from pipeline import plan
        from pipeline.config import slot_deliver_time
        wf, _ = self.workflow()
        limit = wf["jobs"]["deliver"]["timeout-minutes"]
        for cron, slot in plan.GENERATE.items():
            p = plan.plan("schedule", cron, now=self.at(plan.cron_ist(cron)), pending=self.nothing_made)
            self.assertTrue(p["generate"] and p["deliver"], cron)
            self.assertFalse(p["now"], cron)   # waits for the slot time
            h, m = (int(x) for x in slot_deliver_time(slot, CFG).split(":"))
            longest_wait = h * 60 + m - self.ist_minutes(cron)          # if the video were made instantly
            self.assertLess(longest_wait + 10, limit, slot)

    def test_each_slot_is_made_first_and_sent_at_its_time(self):
        from pipeline import plan
        from pipeline.config import slot_deliver_time
        for slot in (1, 2, 3):
            make = self.ist_minutes(next(c for c, s in plan.GENERATE.items() if s == slot))
            send_job = self.ist_minutes(next(c for c, s in plan.DELIVER.items() if s == slot))
            h, m = (int(x) for x in slot_deliver_time(slot, CFG).split(":"))
            at = h * 60 + m
            self.assertLess(make, send_job, slot)
            self.assertGreaterEqual(at - send_job, 10, slot)    # starts early: GitHub can start a few minutes late
            self.assertLessEqual(at - send_job, 4 * 60, slot)   # wait_until waits at most 4 hours
            self.assertGreaterEqual(at - make, 75, slot)        # a video took 37 minutes on GitHub (2026-12-20)
        self.assertEqual([slot_deliver_time(s, CFG) for s in (1, 2, 3)], ["15:00", "17:00", "19:00"])

    def test_plan_for_schedules_and_manual_runs(self):
        from pipeline.plan import plan

        def run(*args, at="16:00"):
            p = plan(*args, now=self.at(at), pending=self.nothing_made)
            return {k: p[k] for k in ("generate", "deliver", "slot", "now")}

        self.assertEqual(run("schedule", "7 10 * * *"), {"generate": True, "deliver": True, "slot": 2, "now": False})
        self.assertEqual(run("schedule", "12 13 * * *", at="18:42"),
                         {"generate": False, "deliver": True, "slot": 3, "now": False})
        self.assertEqual(run("workflow_dispatch", "", "generate-and-send-now", "2"),
                         {"generate": True, "deliver": True, "slot": 2, "now": True})
        self.assertEqual(run("workflow_dispatch", "", "deliver-now", "3")["generate"], False)
        self.assertEqual(run("workflow_dispatch", "", "generate", "")["deliver"], False)
        self.assertEqual(run("workflow_dispatch", "", "outside-clock", "1", at="13:37"),
                         {"generate": True, "deliver": True, "slot": 1, "now": False})   # sends at 15:00
        with self.assertRaises(ValueError):
            plan("schedule", "0 0 * * *")
        with self.assertRaises(ValueError):
            plan("workflow_dispatch", "", "generate", "4")
        with self.assertRaises(ValueError):
            plan("workflow_dispatch", "", "make-everything", "1")

    def test_automatic_runs_do_not_make_a_slot_already_made_today(self):
        """The outside clock and GitHub's late backup runs skip a slot already made today (by hand or by another
        run); if it was not sent yet, they send it at its time."""
        from pipeline.plan import plan
        today = {"date": "2026-12-23", "sent": False}
        sent = {"date": "2026-12-23", "sent": True}
        yesterday = {"date": "2026-12-22", "sent": True}
        for args in (("schedule", "7 8 * * *", "", ""), ("workflow_dispatch", "", "outside-clock", "1")):
            p = plan(*args, now=self.at("14:00"), pending=lambda s: sent)
            self.assertEqual((p["generate"], p["deliver"]), (False, False), args)
            p = plan(*args, now=self.at("14:00"), pending=lambda s: today)
            self.assertEqual((p["generate"], p["deliver"], p["now"]), (False, True, False), args)
            p = plan(*args, now=self.at("14:00"), pending=lambda s: yesterday)
            self.assertEqual((p["generate"], p["deliver"]), (True, True), args)
        # each slot is checked on its own: video 1 made today doesn't stop video 2
        p = plan("schedule", "7 10 * * *", now=self.at("16:00"), pending=lambda s: sent if s == 1 else None)
        self.assertTrue(p["generate"])
        # a backup send run doesn't run at all once the video was sent
        p = plan("schedule", "12 9 * * *", now=self.at("14:42"), pending=lambda s: sent)
        self.assertEqual((p["generate"], p["deliver"]), (False, False))

    def test_manual_runs_are_never_held_back(self):
        from pipeline.plan import plan
        sent = {"date": "2026-12-23", "sent": True}
        for at in ("03:00", "14:00", "23:30"):
            p = plan("workflow_dispatch", "", "generate-and-send-now", "1", now=self.at(at), pending=lambda s: sent)
            self.assertEqual((p["generate"], p["deliver"], p["now"]), (True, True, True), at)
            p = plan("workflow_dispatch", "", "deliver-now", "1", now=self.at(at), pending=lambda s: sent)
            self.assertEqual((p["generate"], p["deliver"], p["now"]), (False, True, True), at)

    def test_automatic_runs_start_nothing_at_night(self):
        """GitHub started the 13:37/15:37/17:37 runs at 23:21, 01:15 and 02:29 IST (2026-12-21/22). A run after
        22:00, or one that only arrives the next day, does nothing."""
        from pipeline.plan import plan
        for cron in ("7 8 * * *", "7 10 * * *", "7 12 * * *", "12 13 * * *"):
            for at in ("22:00", "23:21", "01:15", "02:29", "09:00"):
                p = plan("schedule", cron, now=self.at(at), pending=self.nothing_made)
                self.assertEqual((p["generate"], p["deliver"]), (False, False), (cron, at))
            p = plan("schedule", cron, now=self.at("21:18"), pending=self.nothing_made)   # late but same day
            self.assertTrue(p["deliver"], cron)
        for at in ("22:00", "23:59", "00:30", "05:59"):
            p = plan("workflow_dispatch", "", "outside-clock", "2", now=self.at(at), pending=self.nothing_made)
            self.assertEqual((p["generate"], p["deliver"]), (False, False), at)
        p = plan("workflow_dispatch", "", "outside-clock", "2", now=self.at("15:37"), pending=self.nothing_made)
        self.assertEqual((p["generate"], p["deliver"]), (True, True))

    def test_plan_reads_the_same_state_files_as_the_pipeline(self):
        import tempfile
        from pipeline import plan, state
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            with mock.patch.object(state, "STATE", folder), mock.patch.object(state, "PENDING", folder / "pending.json"), \
                 mock.patch.object(plan, "STATE", folder):
                for slot in (1, 2, 3):
                    self.assertIsNone(plan.load_pending(slot))
                    state.save_pending({"date": "2026-12-23", "slot": slot, "sent": slot == 2}, slot=slot)
                    self.assertEqual(plan.load_pending(slot), state.load_pending(slot=slot), slot)
                (folder / "pending_3.json").write_text("{broken")
                self.assertIsNone(plan.load_pending(3))   # a damaged file counts as nothing made

    def test_plan_writes_the_github_outputs(self):
        import tempfile
        from pipeline import plan

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return SlotTests.at("14:42")

        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out"
            with mock.patch.dict("os.environ", {"EVENT": "schedule", "SCHEDULE": "12 9 * * *", "GITHUB_OUTPUT": str(out)}), \
                 mock.patch.object(plan, "datetime", Clock), mock.patch.object(plan, "load_pending", self.nothing_made):
                plan.main()
            self.assertEqual(out.read_text(), "generate=false\ndeliver=true\nslot=1\nnow=\n")

    def test_runs_read_the_latest_commit_and_the_outside_clock_option_exists(self):
        """A run that waited behind another must see what that run made (the guard) and which story it used."""
        from pipeline import plan
        wf, on = self.workflow()
        self.assertIn(plan.CLOCK, on["workflow_dispatch"]["inputs"]["action"]["options"])
        self.assertEqual(sorted(on["workflow_dispatch"]["inputs"]["action"]["options"]), sorted(plan.MANUAL + (plan.CLOCK,)))
        for job in ("plan", "generate", "deliver"):
            checkout = next(s for s in wf["jobs"][job]["steps"] if str(s.get("uses", "")).startswith("actions/checkout"))
            self.assertEqual(checkout["with"]["ref"], "${{ github.ref_name }}", job)
        sparse = wf["jobs"]["plan"]["steps"][0]["with"]["sparse-checkout"].split()
        self.assertEqual(sorted(sparse), ["pipeline", "state"])

    def test_jobs_follow_the_plan_and_delivery_waits_for_generation(self):
        wf, _ = self.workflow()
        jobs = wf["jobs"]
        self.assertEqual(jobs["generate"]["needs"], "plan")
        self.assertIn("needs.plan.outputs.generate == 'true'", jobs["generate"]["if"])
        self.assertEqual(jobs["deliver"]["needs"], ["plan", "generate"])
        self.assertIn("needs.plan.outputs.deliver == 'true'", jobs["deliver"]["if"])
        for name in ("generate", "deliver"):
            self.assertEqual(jobs[name]["env"]["SLOT"], "${{ needs.plan.outputs.slot }}")

    def test_delivery_job_finds_the_waiting_video_of_its_slot(self):
        import subprocess
        import tempfile
        wf, _ = self.workflow()
        step = next(s for s in wf["jobs"]["deliver"]["steps"] if s.get("id") == "pending")
        cmd = step["run"].replace("python -c", f"{sys.executable} -c")
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d) / "state"
            state_dir.mkdir()
            (state_dir / "pending.json").write_text('{"date": "2026-12-19"}')
            (state_dir / "pending_2.json").write_text('{"date": "2026-12-20"}')
            for slot, want in (("1", "day=2026-12-19"), ("2", "day=2026-12-20"), ("3", "day=")):
                out = Path(d) / f"out{slot}"
                code = (f"import sys; sys.path.insert(0, {str(self.ROOT)!r}); from pipeline import state; "
                        f"state.STATE = __import__('pathlib').Path({str(state_dir)!r}); "
                        f"state.PENDING = state.STATE / 'pending.json'")
                env = dict(os.environ, SLOT=slot, GITHUB_OUTPUT=str(out), PYTHONSTARTUP="")
                # same command as the workflow, with the state folder pointed at the test files
                patched = cmd.replace("from pipeline import state;", code + ";")
                subprocess.run(["bash", "-c", patched], cwd=self.ROOT, env=env, check=True)
                self.assertEqual(out.read_text().strip(), want, slot)

    def test_scheduled_delivery_waits_for_its_slot_time(self):
        tg = mock.Mock()
        video = Path(__file__)
        info = {"date": deliver.now_ist().date().isoformat(), "title": "t", "post_text": "p",
                "telegram_file": str(video), "sent": False}
        with mock.patch.object(deliver.state, "load_pending", return_value=info), \
             mock.patch.object(deliver.state, "save_pending"), \
             mock.patch.object(deliver.Telegram, "from_env", return_value=tg), \
             mock.patch.object(deliver, "WhatsApp", side_effect=deliver.ConfigError("x")), \
             mock.patch.object(deliver, "wait_until") as wait:
            deliver.deliver(json.loads(json.dumps(CFG)), wait=True, slot=2)
        wait.assert_called_once_with("17:00")
        tg.send_delivery.assert_called_once()

    def test_generate_starts_in_the_slot_folder(self):
        import logging
        import tempfile
        from pipeline import config, run

        class Stop(Exception):
            pass

        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(config, "OUTPUT", Path(d)), \
             mock.patch.dict("os.environ", {"GEMINI_API_KEY": "k"}), \
             mock.patch.object(run, "make_llm"), \
             mock.patch.object(run, "get_script", side_effect=Stop):
            try:
                with self.assertRaises(Stop):
                    run.generate(json.loads(json.dumps(CFG)), date(2026, 12, 21), slot=1)
                self.assertTrue((Path(d) / "2026-12-21" / "slot1" / "run.log").exists())
            finally:
                root = logging.getLogger()
                for h in list(root.handlers):
                    if getattr(h, "baseFilename", "").startswith(d) or str(d) in getattr(h, "baseFilename", ""):
                        root.removeHandler(h)
                        h.close()

    def test_a_festival_story_is_told_once_and_later_slots_get_other_stories(self):
        from pipeline import topics
        day = date(2026, 12, 22)
        with mock.patch.object(topics, "load_overrides", return_value={day.isoformat(): "hanuman-sanjeevani"}):
            first = topics.pick_topic(CFG, day, [])
            self.assertEqual(first["id"], "hanuman-sanjeevani")
            history = [{"date": day.isoformat(), "topic_id": first["id"], "deity": first["deity"]}]
            second = topics.pick_topic(CFG, day, history)
            self.assertNotEqual(second["id"], "hanuman-sanjeevani")
            history.append({"date": day.isoformat(), "topic_id": second["id"], "deity": second["deity"]})
            third = topics.pick_topic(CFG, day, history)
            self.assertNotIn(third["id"], {first["id"], second["id"]})


class DeliveryJobTests(unittest.TestCase):
    """The GitHub delivery job installs only requests and PyYAML."""

    def test_delivery_errors_are_reported_without_the_picture_packages(self):
        import subprocess
        root = Path(__file__).resolve().parents[1]
        code = (
            "import sys\n"
            "for n in ('numpy', 'PIL', 'google', 'google.genai', 'fal_client', 'edge_tts', 'imageio_ffmpeg',"
            " 'anthropic', 'httpx'):\n"
            "    sys.modules[n] = None\n"
            "from pipeline import state\n"
            "import pathlib, tempfile\n"
            "state.STATE = pathlib.Path(tempfile.mkdtemp())\n"
            "state.PENDING = state.STATE / 'pending.json'\n"
            "from pipeline.__main__ import main\n"
            "sys.exit(main(['deliver', '--slot', '3', '--now']))\n")
        env = dict(os.environ, TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="", WHATSAPP_TOKEN="")
        r = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("Nothing to send", out)
        self.assertNotIn("ModuleNotFoundError", out)


@unittest.skipUnless(HAVE_GENAI, "google-genai not installed")
class GeminiVoiceTests(unittest.TestCase):
    def test_daily_quota_moves_to_next_model_without_sdk_sleep(self):
        """A used-up free TTS model must fail fast: the SDK's own retry obeys Retry-After (hours) and hung a run."""
        from pipeline import voice

        class _RateLimit(Exception):
            status_code = 429

        made: list[dict] = []
        calls: list[str] = []

        class _Interactions:
            def create(self, model, **kw):
                calls.append(model)
                if model == "tts-a":
                    raise _RateLimit("Rate limit exceeded for model tts-a (limit: 10 requests per day on Free Tier). "
                                     "Please retry in 4h14m21s")
                return mock.Mock(output_audio=mock.Mock(data=b"\x00\x00" * 2400, sample_rate=24000, channels=1))

        class _Client:
            def __init__(self, api_key, http_options):
                made.append(http_options)
                self.interactions = _Interactions()

        cfg = json.loads(json.dumps(CFG))
        cfg["voice"]["gemini"] = {"models": ["tts-a", "tts-b"], "voice": "Charon", "requests_per_minute": 0}
        out = Path(self.id().replace(".", "_") + ".wav")
        try:
            with mock.patch("google.genai.Client", _Client), mock.patch.object(voice, "_gemini_dead", set()), \
                    mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test"}), \
                    mock.patch("pipeline.voice.time.sleep") as sleep:
                voice._gemini(cfg, "जय श्री कृष्ण", out)
            self.assertEqual(made[0]["retry_options"], {"attempts": 1})
            self.assertEqual(calls, ["tts-a", "tts-b"])
            self.assertTrue(all(c.args[0] <= 5 for c in sleep.call_args_list), sleep.call_args_list)  # pacing only
            self.assertEqual(out.read_bytes()[:4], b"RIFF")
        finally:
            out.unlink(missing_ok=True)

    def test_busy_voice_model_gets_three_tries_then_next_model_and_next_scene_starts_with_best(self):
        from pipeline import voice

        class _Busy(Exception):
            status_code = 503

        calls: list[str] = []
        busy_left = {"tts-a": 3}

        class _Interactions:
            def create(self, model, **kw):
                calls.append(model)
                if busy_left.get(model, 0) > 0:
                    busy_left[model] -= 1
                    raise _Busy("This model is currently experiencing high demand.")
                return mock.Mock(output_audio=mock.Mock(data=b"\x00\x00" * 2400, sample_rate=24000, channels=1))

        class _Client:
            def __init__(self, api_key, http_options):
                self.interactions = _Interactions()

        cfg = json.loads(json.dumps(CFG))
        cfg["voice"]["gemini"] = {"models": ["tts-a", "tts-b"], "voice": "Charon", "requests_per_minute": 0}
        out = Path(self.id().replace(".", "_") + ".wav")
        try:
            with mock.patch("google.genai.Client", _Client), mock.patch.object(voice, "_gemini_dead", set()), \
                    mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test"}), \
                    mock.patch("pipeline.voice.time.sleep") as sleep:
                voice._gemini(cfg, "जय श्री कृष्ण", out)
                self.assertEqual(calls, ["tts-a", "tts-a", "tts-a", "tts-b"])
                self.assertEqual([c.args[0] for c in sleep.call_args_list if c.args[0] > 5], [10.0, 20.0])
                voice._gemini(cfg, "राधे राधे", out)  # next scene: the best voice model first again
            self.assertEqual(calls[4:], ["tts-a"])
        finally:
            out.unlink(missing_ok=True)


@unittest.skipUnless(HAVE_GENAI, "google-genai not installed")
class GeminiTests(unittest.TestCase):
    """The real google-genai SDK against a fake HTTP server: request format, fallbacks, failure handling."""

    GOOD = {"verdict": "pass", "score": 8, "problems": [], "fix_hint": ""}

    def make(self, replies: dict):
        """replies: model -> list of (status, json) answered in turn, or an exception to raise (no answer)."""
        seen: list[tuple[str, dict]] = []
        self.timeouts: list = []

        def handler(req):
            model = req.url.path.split("/models/")[1].split(":")[0]
            seen.append((model, json.loads(req.content)))
            self.timeouts.append((req.extensions.get("timeout") or {}).get("read"))
            item = replies[model].pop(0)
            if isinstance(item, Exception):
                raise item
            status, body = item
            return httpx.Response(status, json=body)

        from pipeline.llm import GeminiLLM

        cfg = json.loads(json.dumps(CFG))
        cfg["llm"]["gemini"].update(requests_per_minute=0, script_models=["m1", "m2", "m3"], qa_models=["q1", "q2"])
        client = genai.Client(api_key="test", http_options=gtypes.HttpOptions(
            httpx_client=httpx.Client(transport=httpx.MockTransport(handler))))
        return GeminiLLM(cfg, client=client), seen

    def test_request_format_and_model_fallback(self):
        llm, seen = self.make({"m1": [(429, _quota_error("PerDay"))],
                               "m2": [(404, {"error": {"code": 404, "status": "NOT_FOUND", "message": "gone"}})],
                               "m3": [(200, _gemini_reply(self.GOOD)), (200, _gemini_reply(self.GOOD))]})
        img = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}}
        res = llm.json_call(system="sys", content=[img, {"type": "text", "text": "check"}],
                            schema=prompts.VISUAL_QA_SCHEMA, effort="high", what="writer")
        self.assertEqual(res, self.GOOD)
        self.assertEqual([m for m, _ in seen], ["m1", "m2", "m3"])
        body = seen[-1][1]
        self.assertEqual(body["systemInstruction"]["parts"][0]["text"], "sys")
        self.assertEqual(body["generationConfig"]["responseJsonSchema"], prompts.VISUAL_QA_SCHEMA)
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        self.assertIn("inlineData", body["contents"][0]["parts"][0])
        self.assertTrue(all(s["threshold"] == "BLOCK_ONLY_HIGH" for s in body["safetySettings"]))
        self.assertEqual(llm.usage, {"input_tokens": 100, "output_tokens": 15})
        # used-up and missing models are skipped for the rest of the run
        llm.json_call(system="s", content="again", schema=prompts.VISUAL_QA_SCHEMA, what="reviewer")
        self.assertEqual([m for m, _ in seen][3:], ["m3"])

    def test_per_minute_limit_waits_and_retries_same_model(self):
        llm, seen = self.make({"q1": [(429, _quota_error("PerMinute")), (200, _gemini_reply(self.GOOD))]})
        with mock.patch("pipeline.llm.time.sleep") as sleep:
            res = llm.json_call(system="s", content="x", schema=prompts.VISUAL_QA_SCHEMA, effort="low",
                                what="qa", role="qa")
        self.assertEqual(res["verdict"], "pass")
        self.assertEqual([m for m, _ in seen], ["q1", "q1"])
        sleep.assert_called_once_with(3.0)
        self.assertEqual(seen[0][1]["generationConfig"]["thinkingConfig"], {"thinking_level": "LOW"})

    BUSY = {"error": {"code": 503, "status": "UNAVAILABLE",
                      "message": "This model is currently experiencing high demand. Please try again later."}}

    def test_busy_model_gets_three_tries_then_lighter_model_and_next_request_starts_with_best(self):
        llm, seen = self.make({"q1": [(503, self.BUSY)] * 3 + [(200, _gemini_reply(self.GOOD))],
                               "q2": [(200, _gemini_reply(self.GOOD))]})
        with mock.patch("pipeline.llm.time.sleep") as sleep:
            res = llm.json_call(system="s", content="x", schema=prompts.VISUAL_QA_SCHEMA, what="qa", role="qa")
            self.assertEqual(res, self.GOOD)
            self.assertEqual([m for m, _ in seen], ["q1", "q1", "q1", "q2"])
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [10.0, 20.0])  # 10 s, then 20 s
            llm.json_call(system="s", content="y", schema=prompts.VISUAL_QA_SCHEMA, what="qa", role="qa")
        self.assertEqual([m for m, _ in seen][4:], ["q1"])  # busy is not remembered: the best model first again

    def test_no_answer_counts_as_a_busy_try_with_short_timeouts(self):
        llm, seen = self.make({"q1": [httpx.ReadTimeout("no answer"), (200, _gemini_reply(self.GOOD))],
                               "m1": [(200, _gemini_reply(self.GOOD))]})
        with mock.patch("pipeline.llm.time.sleep") as sleep:
            llm.json_call(system="s", content="x", schema=prompts.VISUAL_QA_SCHEMA, what="qa", role="qa")
            llm.json_call(system="s", content="x", schema=prompts.VISUAL_QA_SCHEMA, what="writer", role="script")
        self.assertEqual([m for m, _ in seen], ["q1", "q1", "m1"])
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [10.0])
        self.assertEqual(self.timeouts, [120.0, 120.0, 300.0])  # a hung check gives up after 2 min, not 10

    def test_declined_or_malformed_replies_try_next_model_then_fail(self):
        from pipeline.llm import LLMError

        llm, seen = self.make({"q1": [(200, _gemini_reply(self.GOOD, finish="SAFETY"))],
                               "q2": [(200, _gemini_reply({"verdict": "great"}))]})
        with self.assertRaises(LLMError) as ctx:
            llm.json_call(system="s", content="x", schema=prompts.VISUAL_QA_SCHEMA, what="qa", role="qa")
        self.assertIn("SAFETY", str(ctx.exception))
        self.assertIn("schema", str(ctx.exception))
        self.assertEqual([m for m, _ in seen], ["q1", "q2"])

    def test_provider_switch(self):
        from pipeline.config import ConfigError
        from pipeline.llm import GeminiLLM, llm_key_name, llm_ready, make_llm

        cfg = json.loads(json.dumps(CFG))
        self.assertEqual(cfg["llm"]["provider"], "gemini")
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertFalse(llm_ready(cfg))
            with self.assertRaises(ConfigError):
                make_llm(cfg)
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "k"}, clear=True):
            self.assertTrue(llm_ready(cfg))
            self.assertIsInstance(make_llm(cfg), GeminiLLM)
        cfg["llm"]["provider"] = "claude"
        self.assertEqual(llm_key_name(cfg), "ANTHROPIC_API_KEY")


if __name__ == "__main__":
    unittest.main()
