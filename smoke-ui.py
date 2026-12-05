#!/usr/bin/env python3
"""Run mobile browser suites on a private dry-run instance; never control input."""
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from verify import LITRA_STUB

here=Path(__file__).resolve().parent
with tempfile.TemporaryDirectory(prefix='mage-hand-ui-') as directory:
    temporary=Path(directory)
    token=secrets.token_urlsafe(24)
    (temporary/'token').write_text(token)
    stub=temporary/'litra-ctl'; stub.write_text(LITRA_STUB); stub.chmod(0o700)
    (temporary/'bleak.py').write_text("raise ImportError('Disabled in browser smoke tests')\n")
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    base=f'http://127.0.0.1:{port}'
    env=dict(os.environ, PHONE_REMOTE_TOKEN_FILE=str(temporary/'token'),
        PHONE_REMOTE_DEVICES_FILE=str(temporary/'devices.json'),LITRA_CTL=str(stub),
        PHONE_REMOTE_TEST_BASE_URL=base,PHONE_REMOTE_TEST_STUB_LOG=str(temporary/'litra-ctl.log'))
    env['PYTHONPATH']=str(temporary)+os.pathsep+env.get('PYTHONPATH','')
    with (temporary/'server.log').open('w') as log:
        server=subprocess.Popen([sys.executable,str(here/'server.py'),'--dry-run',
            '--host','127.0.0.1','--port',str(port)],env=env,stdout=log,stderr=log)
        try:
            for _ in range(60):
                try:
                    request=urllib.request.Request(base+'/health',headers={'X-Remote-Token':token})
                    with urllib.request.urlopen(request,timeout=1) as response:
                        data=json.loads(response.read())
                    assert data['backend'].startswith('log'), 'Live input backend is forbidden in UI smoke tests'
                    break
                except OSError:
                    if server.poll() is not None: raise RuntimeError('Dry-run server exited')
                    time.sleep(.1)
            else: raise RuntimeError('Dry-run server did not become ready')
            for name in ('check-ui.py','check-bluetooth-ui.py','check-hub-ui.py'):
                print('Running '+name,flush=True)
                subprocess.run([sys.executable,str(here/name)],env=env,check=True)
        finally:
            server.terminate()
            try: server.wait(timeout=5)
            except subprocess.TimeoutExpired: server.kill(); server.wait()
print('PASS: isolated UI smoke suites completed; no live services, input, pairing, or lights changed')
