import cv2, numpy as np, pathlib, pytest
from app.pipeline import Pipeline
from app.identity import Gallery
from app.types import Frame

IMG = pathlib.Path(__file__).parent / "selfie.jpeg"


@pytest.fixture(scope="module")
def pipe(tmp_path_factory):
    p = Pipeline(gallery=Gallery(tmp_path_factory.mktemp("g") / "g.json"))
    p.warmup()
    return p


def burst(n=10):
    img = cv2.imread(str(IMG))
    img = cv2.resize(img, None, fx=0.6, fy=0.6)
    return [Frame(img.copy(), i * 0.07) for i in range(n)]


def test_static_photo_never_allowed(pipe):
    frames = burst()
    for f in frames: pipe.analyse_frame(f)
    embs = [pipe.engine.embed(f) for f in frames[:5]]
    pipe.gallery.enroll("p1", "Test", [e for e in embs if e is not None] * 1)
    out = pipe.decide(burst(), claimed_id="p1")
    print(out)
    assert out["outcome"] != "ALLOW"


def test_bad_frame_count_denied(pipe):
    assert pipe.decide(burst(2))["outcome"] == "DENY"


def test_failsafe_on_exception(pipe, monkeypatch):
    monkeypatch.setattr(pipe, "_decide", lambda *a, **k: 1 / 0)
    assert pipe.decide(burst())["outcome"] != "ALLOW"
