"""针对正在运行的服务做接口与真实音频流冒烟测试。"""
import os
import requests

BASE = os.environ.get("QQM_TEST_BASE", "http://127.0.0.1:8770")
s = requests.Session()

checks = [
    ("/health", {}),
    ("/api/search", {"kw": "七里香", "kind": 0, "n": 5}),
    ("/api/search", {"kw": "周杰伦", "kind": 1, "n": 3}),
    ("/api/search", {"kw": "七里香", "kind": 2, "n": 3}),
    ("/api/search", {"kw": "七里香", "kind": 3, "n": 3}),
    ("/api/recommend/playlists", {"n": 4}),
    ("/api/playlist", {"dissid": 7884463000, "n": 130}),
    ("/api/toplists", {}),
    ("/api/top", {"topId": 27, "n": 10}),
    ("/api/radio", {"n": 5}),
    ("/api/daily", {"n": 8}),
    ("/api/square", {"n": 30}),
    ("/api/artist", {"mid": "0025NhlN2yWrP4", "n": 5}),
    ("/api/album", {"mid": "003DFRzD192KKD"}),
    ("/api/lyric", {"mid": "004Z8Ihr0JIu5s"}),
    ("/api/my/playlists", {}),
    ("/api/my/fav", {"n": 10}),
    ("/api/qualities", {"mid": "004Z8Ihr0JIu5s", "media_mid": "0012Ez0a1tFcOI"}),
    ("/qr2/start", {}),
]
for path, params in checks:
    response = s.get(BASE + path, params=params, timeout=180)
    response.raise_for_status()
    data = response.json()
    print(path, response.status_code, len(data.get("items") or data.get("lines") or []))

for quality in ["auto", "aac96", "128", "320", "flac", "hires", "master"]:
    response = s.get(BASE + "/stream", params={
        "mid": "004Z8Ihr0JIu5s", "media_mid": "0012Ez0a1tFcOI", "quality": quality
    }, headers={"Range": "bytes=0-63"}, timeout=90)
    response.raise_for_status()
    assert response.status_code in (200, 206) and response.content
    print("STREAM", quality, response.status_code, response.headers.get("Content-Type"), response.content[:8])
print("PASS")
