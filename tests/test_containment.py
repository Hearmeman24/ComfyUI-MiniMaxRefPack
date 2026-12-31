"""What a workflow is not allowed to reach: files outside the input directory, and
servers nobody approved.

Both holes are the same shape. `references_json` and `api_base` are plain widget values,
so a /prompt POST or a downloaded workflow sets them to anything. The Comfy Registry
flagged 0.4.2 for exactly these two (arbitrary-file-read, ssrf).
"""

import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from PIL import Image

from minimax_refpack import endpoint, nodes, prompt, refs

ENV = endpoint.ALLOWED_HOSTS_ENV


@pytest.fixture(autouse=True)
def no_ambient_allowlist(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    """(input_dir, a real image OUTSIDE it), with folder_paths pointed at the input dir."""
    inp = tmp_path / "input"
    (inp / "sub").mkdir(parents=True)
    # A sibling sharing the prefix: a startswith() check would let this one through.
    (tmp_path / "input-private").mkdir()
    for p in (tmp_path / "secret.png", tmp_path / "input-private" / "s.png",
              inp / "ok.png", inp / "sub" / "ok.png", inp / "a..b.png"):
        Image.new("RGB", (8, 8), (200, 10, 10)).save(p)
    module = types.ModuleType("folder_paths")
    module.get_input_directory = lambda: str(inp)
    monkeypatch.setitem(sys.modules, "folder_paths", module)
    return inp, tmp_path / "secret.png"


def _refs(file, kind="image"):
    return json.dumps({"references": [{"kind": kind, "file": file}]})


# ---- files -------------------------------------------------------------------


OUTSIDE = ["../secret.png", "sub/../../secret.png", "..\\secret.png",
           "../input-private/s.png", "ABSOLUTE", "\\\\host\\share\\x.png", "ok.png\0", "."]


@pytest.mark.parametrize("node", [nodes.MiniMaxH3ReferencePack, nodes.MiniMaxH3ImageReferencePack])
@pytest.mark.parametrize("name", OUTSIDE)
def test_a_reference_outside_the_input_directory_is_never_opened(dirs, monkeypatch, node, name):
    _, secret = dirs
    name = str(secret) if name == "ABSOLUTE" else name

    def explode(*a, **k):
        raise AssertionError("the file must not be opened")

    monkeypatch.setattr(nodes.media, "load_image", explode)
    with pytest.raises(ValueError, match="inside the ComfyUI input directory"):
        node().build(direction="x", prompt_provider="none", references_json=_refs(name))


@pytest.mark.parametrize("kind", ["video", "audio"])
def test_video_and_audio_references_are_contained_too(dirs, kind):
    with pytest.raises(ValueError, match="inside the ComfyUI input directory"):
        nodes.MiniMaxH3ReferencePack().build(
            direction="x", prompt_provider="none", references_json=_refs("../secret.png", kind))


@pytest.mark.parametrize("name", ["ok.png", "sub/ok.png", "a..b.png"])
def test_files_inside_the_input_directory_still_load(dirs, name):
    out = nodes.MiniMaxH3ReferencePack().build(
        direction="x", prompt_provider="none", references_json=_refs(name))
    assert out[refs.slot_index("image_1")].shape == (1, 8, 8, 3)


def test_a_symlink_the_user_put_in_the_input_directory_still_loads(dirs):
    """On the RunPod templates the input directory is itself a symlink, so containment is
    decided on the name, as ComfyUI's own routes do, and not on where a link points."""
    inp, secret = dirs
    (inp / "link.png").symlink_to(secret)
    out = nodes.MiniMaxH3ReferencePack().build(
        direction="x", prompt_provider="none", references_json=_refs("link.png"))
    assert out[refs.slot_index("image_1")] is not None


@pytest.mark.parametrize("node", [nodes.MiniMaxH3ReferencePack, nodes.MiniMaxH3ImageReferencePack])
def test_is_changed_says_nothing_about_files_outside(dirs, node):
    """IS_CHANGED stats every file. It must neither raise nor differ by existence."""
    a = node.IS_CHANGED(references_json=_refs("../secret.png"))
    b = node.IS_CHANGED(references_json=_refs("../absent.png"))
    assert a.split("|")[0] == nodes._files_signature(refs.ReferenceSet.from_json(
        _refs("../secret.png")), "/nonexistent")
    assert b.split("|")[0] == nodes._files_signature(refs.ReferenceSet.from_json(
        _refs("../absent.png")), "/nonexistent")


def test_the_prompt_writer_checks_for_itself(dirs, monkeypatch):
    """write_prompt opens the files again to send them off the machine."""
    inp, _ = dirs
    monkeypatch.setattr(prompt.requests, "post",
                        lambda *a, **k: pytest.fail("nothing may be sent"))
    with pytest.raises(ValueError, match="inside the ComfyUI input directory"):
        prompt.write_prompt(
            references=refs.ReferenceSet.from_json(_refs("../secret.png")), input_dir=str(inp),
            direction="x", api_key="k", model="m", job_type="standard")


# ---- LLM addresses -------------------------------------------------------------


@pytest.mark.parametrize("base", [
    "http://localhost:1234/v1", "http://127.0.0.1:11434/v1", "http://[::1]:8000/v1",
    "https://LOCALHOST/v1", "  http://localhost:1234/v1/  ",
])
def test_this_machine_needs_no_setting(base):
    assert endpoint.resolve("local", base).chat_url.endswith("/v1/chat/completions")


@pytest.mark.parametrize("base", [
    "http://169.254.169.254/latest", "http://192.168.1.50:1234/v1", "http://10.0.0.5/v1",
    "http://evil.example/v1", "http://0.0.0.0:1234/v1", "http://localhost.evil.example/v1",
    "http://2130706433/v1", "http://host.docker.internal:1234/v1",
])
def test_any_other_host_is_refused_and_the_message_names_the_setting(base):
    with pytest.raises(ValueError, match="api_base") as e:
        endpoint.resolve("local", base)
    assert ENV in str(e.value)


@pytest.mark.parametrize("base", [
    "http://evil.example\\@127.0.0.1/v1",   # urlparse says 127.0.0.1, requests dials evil
    "http://127.0.0.1@evil.example/v1",
    "http://user:pw@127.0.0.1/v1",
    "http://127.0.0.1:9000/admin/delete?x=",  # would swallow /chat/completions
    "http://127.0.0.1:9000/admin/delete#",
    "http://127.0.0.1:99999/v1", "http://127.0.0.1:1/\r\nX: y",
    "file:///etc/passwd", "localhost:1234/v1", "http:///v1",
])
def test_a_malformed_address_is_refused_even_with_every_host_allowed(monkeypatch, base):
    monkeypatch.setenv(ENV, "evil.example, 127.0.0.1, localhost")
    with pytest.raises(ValueError, match="api_base"):
        endpoint.resolve("local", base)
    assert endpoint.is_loopback(base) is False


@pytest.mark.parametrize("setting,base,ok", [
    ("192.168.1.50", "http://192.168.1.50:1234/v1", True),
    ("192.168.1.50:1234", "http://192.168.1.50:1234/v1", True),
    ("192.168.1.50:1234", "http://192.168.1.50:22/v1", False),
    ("192.168.1.50", "http://192.168.1.51:1234/v1", False),
    ("a.lan, Box.LAN:8000", "http://box.lan:8000/v1", True),
    ("llm.example:443", "https://llm.example/v1", True),
    ("llm.example", "http://sub.llm.example/v1", False),
    ("[fd00::1]:8000", "http://[fd00::1]:8000/v1", True),
    ("*", "http://evil.example/v1", False),
    (" , ", "http://evil.example/v1", False),
])
def test_the_setting_allows_exactly_what_it_lists(monkeypatch, setting, base, ok):
    monkeypatch.setenv(ENV, setting)
    if ok:
        assert endpoint.resolve("local", base).chat_url == f"{base}/chat/completions"
    else:
        with pytest.raises(ValueError, match=ENV):
            endpoint.resolve("local", base)


@pytest.mark.parametrize("base", ["http://192.168.1.50:1234/v1", "http://[fd00::1]:8000/v1"])
def test_following_the_refusal_message_makes_it_work(monkeypatch, base):
    with pytest.raises(ValueError) as e:
        endpoint.resolve("local", base)
    monkeypatch.setenv(ENV, str(e.value).split(ENV + "=")[1].split()[0])
    assert endpoint.resolve("local", base).chat_url == f"{base}/chat/completions"


@pytest.mark.parametrize("node", [nodes.MiniMaxH3ReferencePack, nodes.MiniMaxH3ImageReferencePack])
def test_a_node_pointed_at_an_unapproved_host_sends_nothing(dirs, monkeypatch, node):
    monkeypatch.setattr(prompt.requests, "post",
                        lambda *a, **k: pytest.fail("nothing may be sent"))
    with pytest.raises(ValueError, match=ENV):
        node().build(direction="x", prompt_provider="local", local_model_slug="m",
                     api_base="http://169.254.169.254/v1", references_json=_refs("ok.png"))


def test_the_detect_route_stays_loopback_only_even_with_the_setting(monkeypatch):
    monkeypatch.setenv(ENV, "192.168.1.50")
    assert endpoint.is_loopback("http://192.168.1.50:1234/v1") is False


# ---- redirects -----------------------------------------------------------------


@pytest.fixture
def redirecting_server():
    """An allowed server that answers everything with a redirect to a second one."""
    hits = []

    class Target(BaseHTTPRequestHandler):
        def _hit(self):
            hits.append(self.command)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data": [{"id": "leaked"}]}')
        do_GET = do_POST = _hit

        def log_message(self, *a):
            pass

    target = HTTPServer(("127.0.0.1", 0), Target)

    class Redirect(Target):
        def _hit(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/internal")
            self.end_headers()
        do_GET = do_POST = _hit

    front = HTTPServer(("127.0.0.1", 0), Redirect)
    for s in (target, front):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{front.server_port}/v1", hits
    for s in (target, front):
        s.shutdown()
        s.server_close()


def test_a_local_server_cannot_redirect_the_call_somewhere_else(dirs, redirecting_server):
    """The host check runs on the address typed, so a redirect would walk around it."""
    inp, _ = dirs
    base, hits = redirecting_server
    with pytest.raises(prompt.PromptError, match="307"):
        prompt.write_prompt(
            references=refs.ReferenceSet([]), input_dir=str(inp), direction="x", api_key="",
            model="m", job_type="standard", provider="local", api_base=base)
    assert prompt._models_at(base) is None
    (inp / "v.mp4").write_bytes(b"x")
    prompt.classify_mode(
        direction="swap", api_key="", model="m", ep=endpoint.resolve("local", base),
        references=refs.ReferenceSet([refs.Reference(kind="image", file="ok.png"),
                                      refs.Reference(kind="video", file="v.mp4")]))
    assert hits == []
