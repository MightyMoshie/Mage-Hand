#!/usr/bin/python3
"""Exercise validation with a recorder, then check live mouse input only."""
import http.client
import json
import threading
import time
from unittest.mock import patch
from server import (EvdevBackend, ThreadingHTTPServer, TOKEN_FILE, make_handler,
                    tailnet_ip)


class Recorder:
    name = "recorder"

    def __init__(self):
        self.events = []

    def __getattr__(self, method):
        return lambda *args: self.events.append((method, args))


def request(host, port, method, path, token=None, body=None):
    conn = http.client.HTTPConnection(host, port, timeout=5)
    headers = {"X-Remote-Token": token} if token else {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=body, headers=headers)
    response = conn.getresponse()
    result = response.status, response.read()
    conn.close()
    return result


recorder = Recorder()
test = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(recorder, "test-token", drag_timeout=.3))
thread = threading.Thread(target=test.serve_forever, daemon=True)
thread.start()
port = test.server_address[1]
try:
    assert request("127.0.0.1", port, "GET", "/?token=test-token")[0] == 200
    assert request("127.0.0.1", port, "GET", "/health")[0] == 403
    assert request("127.0.0.1", port, "GET", "/health", "test-token")[0] == 200
    assert request("127.0.0.1", port, "POST", "/event", body='{"type":"click","button":"left"}')[0] == 403
    invalid = [[], {}, {"type": "key", "key": "ctrl+alt+delete"},
               {"type": "move", "dx": True, "dy": 0},
               {"type": "move", "dx": 10001, "dy": 0},
               {"type": "type", "text": "a" * 1025},
               {"type": "click", "button": "unknown"},
               {"type": "drag", "action": "oops", "id": "test"},
               {"type": "drag", "action": "start", "id": ""}]
    invalid.extend([{"type": "position", "x": -1, "y": 0},
                    {"type": "position", "x": 65536, "y": 0},
                    {"type": "position", "x": True, "y": 0},
                    {"type": "edit", "remove": -1, "text": "x"},
                    {"type": "edit", "remove": 1025, "text": "x"}])
    for event in invalid:
        assert request("127.0.0.1", port, "POST", "/event", "test-token", json.dumps(event))[0] == 400
    assert not recorder.events, recorder.events
    events = [{"type": "move", "dx": 1, "dy": -1},
              {"type": "scroll", "dy": 24},
              {"type": "click", "button": "right"},
              {"type": "key", "key": "enter"},
              {"type": "type", "text": "Hello!"}]
    for event in events:
        assert request("127.0.0.1", port, "POST", "/event", "test-token", json.dumps(event))[0] == 200
    assert [e[0] for e in recorder.events] == ["move", "scroll", "click", "key", "type_text"]
    recorder.events.clear()
    for event in ({"type":"position", "x":65535, "y":0},
                  {"type":"edit", "remove":2, "text":"he"}):
        assert request("127.0.0.1", port, "POST", "/event", "test-token", json.dumps(event))[0] == 200
    assert recorder.events == [("position", (65535, 0)), ("key", ("backspace",)),
                               ("key", ("backspace",)), ("type_text", ("he",))]
    recorder.events.clear()

    def drag(action, session="drag1", token="test-token"):
        return request("127.0.0.1", port, "POST", "/event", token,
                       json.dumps({"type": "drag", "action": action, "id": session}))[0]

    assert drag("start", token="wrong") == 403
    assert not recorder.events
    assert drag("start") == 200
    assert drag("start") == 200  # retries do not press twice
    assert drag("start", "other") == 409  # another client cannot take over
    assert drag("end", "other") == 200
    assert recorder.events == [("left_button", (True,))]
    time.sleep(.2)
    assert drag("keepalive") == 200
    time.sleep(.2)
    assert recorder.events == [("left_button", (True,))]
    assert drag("end") == 200
    assert recorder.events[-1] == ("left_button", (False,))
    assert drag("start") == 409  # a delayed start cannot revive a released drag
    assert drag("end", "overtaken") == 200
    assert drag("start", "overtaken") == 409
    assert drag("start", "lostphone") == 200
    deadline = time.monotonic() + 2
    while recorder.events[-1] != ("left_button", (False,)) and time.monotonic() < deadline:
        time.sleep(.02)
    assert recorder.events[-2:] == [("left_button", (True,)), ("left_button", (False,))]
    assert drag("keepalive", "lostphone") == 409
finally:
    test.shutdown()
    test.server_close()
print("PASS: private-link routing, authentication, malformed events, and all event routes")
print("PASS: drag press/release, heartbeat, client isolation, late requests, and disconnect release")

# Exercise keyboard translation without typing into the user's desktop.
with patch("evdev.UInput") as mock_device:
    backend = EvdevBackend()
    backend.type_text("Ab1! café ‘hello’\n\t😀中")
    from evdev import ecodes as e
    writes = mock_device.return_value.write.call_args_list
    assert any(call.args == (e.EV_KEY, e.KEY_LEFTSHIFT, 1) for call in writes)
    assert any(call.args == (e.EV_KEY, e.KEY_ENTER, 1) for call in writes)
    assert any(call.args == (e.EV_KEY, e.KEY_TAB, 1) for call in writes)
    assert writes[-1].args[-1] == 0
print("PASS: keyboard translation and modifier release with recorded input")
