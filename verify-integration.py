#!/usr/bin/env python3
"""Regression checks for hardware-free integration boundaries."""
import http.client
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from server import DeviceRegistry, LitraLight, ThreadingHTTPServer, make_handler

class IntegrationChecks(unittest.TestCase):
    def test_https_link_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            token=Path(directory)/'token'; token.write_text('temporary-test-token')
            env=dict(os.environ,PHONE_REMOTE_TOKEN_FILE=str(token))
            env.pop('PHONE_REMOTE_HTTPS_URL',None)
            script=str(Path(__file__).with_name('show-url.py'))
            result=subprocess.run([sys.executable,script,'--bluetooth','--https-base','https://node.example/'],env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0)
            self.assertEqual(result.stdout.strip(),'https://node.example/?token=temporary-test-token')
            for options in (['--bluetooth'],['--https-base','http://node.example'],['--https-base','https://user:pass@node.example']):
                result=subprocess.run([sys.executable,script,*options],env=env,capture_output=True,text=True)
                self.assertNotEqual(result.returncode,0)
                self.assertNotIn('temporary-test-token',result.stdout+result.stderr)

    def test_live_and_dry_run_modes_cannot_be_combined(self):
        result=subprocess.run([sys.executable,str(Path(__file__).with_name('server.py')),
            '--dry-run','--require-evdev'],capture_output=True,text=True)
        self.assertEqual(result.returncode,2)

    def test_existing_registry_survives_config_path_move(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); destination=root/'config'/'devices.json'
            destination.parent.mkdir()
            device={'id':'existing','name':'Beam','kind':'litra','address':'SERIAL','driver':'litra'}
            legacy=root/'devices.json'; legacy.write_text(json.dumps([device]))
            with patch('hub.HERE',root),patch('hub.DEVICES_FILE',destination),patch.dict(os.environ):
                os.environ.pop('PHONE_REMOTE_DEVICES_FILE',None)
                registry=DeviceRegistry(destination)
                self.assertEqual(registry.list(),[device])
                registry.add('Second','ble','AA:BB')
                self.assertEqual(len(json.loads(destination.read_text())),2)
                self.assertEqual(json.loads(legacy.read_text()),[device])

    def test_real_cli_listing_and_legacy_rows(self):
        light=LitraLight(ctl=sys.executable)
        output=('Discovered Litra Beams:\n'
                'Serial Number: aa:bb:cc:dd:ee:ff, Path: /dev/hidraw4\n'
                'Serial Number: SECOND-LIGHT, Path: /dev/hidraw5\n'
                'aa:bb:cc:dd:ee:ff\n')
        with patch.object(light,'_run',return_value=output):
            self.assertEqual(light.list_serials(),['aa:bb:cc:dd:ee:ff','SECOND-LIGHT'])

    def test_registry_save_failure_keeps_previous_state(self):
        with tempfile.TemporaryDirectory() as directory:
            registry=DeviceRegistry(Path(directory)/'devices.json')
            device=registry.add('Beam','litra','SERIAL')
            original=registry.list()
            with patch.object(registry,'_save_locked',side_effect=OSError('Disk unavailable')):
                with self.assertRaises(OSError): registry.add('Other','ble','AA:BB')
                self.assertEqual(registry.list(),original)
                with self.assertRaises(OSError): registry.remove(device['id'])
                self.assertEqual(registry.list(),original)

    def test_light_command_does_not_block_mouse(self):
        entered=threading.Event(); release=threading.Event(); moves=[]; replies=[]
        class Light:
            available=True
            def apply(self,**kwargs):
                entered.set()
                if not release.wait(3): raise RuntimeError('Test timed out')
                return 'Power: On'
        class Input:
            name='recorder'
            def move(self,dx,dy): moves.append((dx,dy))
        with tempfile.TemporaryDirectory() as directory:
            registry=DeviceRegistry(Path(directory)/'devices.json')
            handler=make_handler(Input(),'test',light=Light(),registry=registry)
            server=ThreadingHTTPServer(('127.0.0.1',0),handler)
            serving=threading.Thread(target=server.serve_forever,daemon=True); serving.start()
            def request(path,body):
                connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=2)
                try:
                    connection.request('POST',path,json.dumps(body),{'X-Remote-Token':'test','Content-Type':'application/json'})
                    response=connection.getresponse(); response.read(); return response.status
                finally: connection.close()
            def command():
                try: replies.append(request('/light',{'action':'on'}))
                except Exception as error: replies.append(error)
            light=threading.Thread(target=command,daemon=True)
            try:
                light.start(); self.assertTrue(entered.wait(1))
                self.assertEqual(request('/event',{'type':'move','dx':2,'dy':3}),200)
                self.assertFalse(release.is_set())
                self.assertEqual(moves,[(2,3)])
            finally:
                release.set(); light.join(3); server.shutdown(); server.server_close()
            self.assertEqual(replies,[200])

if __name__=='__main__': unittest.main(verbosity=2)
