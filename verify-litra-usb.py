#!/usr/bin/env python3
"""Check the litra-rs adapter contract without opening any real HID device."""
import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('usb_adapter',Path(__file__).parent/'tools/litra-rs-ctl.py')
adapter=importlib.util.module_from_spec(spec); spec.loader.exec_module(adapter)
BEAM={'device_type':'beam','serial_number':'TEST-BEAM','device_path':'/dev/hidraw-test',
    'is_on':False,'brightness_in_lumen':140,'temperature_in_kelvin':2700,
    'minimum_brightness_in_lumen':30,'maximum_brightness_in_lumen':400}

class AdapterChecks(unittest.TestCase):
    def setUp(self): self.rows=[copy.deepcopy(BEAM)]; self.commands=[]; self.ignore=False
    def driver(self,*args):
        if args==('devices','--json'): return json.dumps(self.rows)
        self.commands.append(args)
        self.assertEqual(args[1:3],('--serial-number','TEST-BEAM'))
        if self.ignore: return ''
        field={'brightness':'brightness_in_lumen','temperature':'temperature_in_kelvin'}.get(args[0])
        if field: self.rows[0][field]=int(args[-1])
        else: self.rows[0]['is_on']=args[0]=='on'
        return ''
    def invoke(self,*args):
        output=io.StringIO()
        with patch.object(adapter,'run',side_effect=self.driver),patch.object(sys,'argv',['adapter',*args]),contextlib.redirect_stdout(output):
            adapter.main()
        return output.getvalue()
    def test_discovery_matches_hub_serial_format(self):
        other=copy.deepcopy(BEAM); other.update(device_type='glow',serial_number='GLOW')
        self.rows.append(other)
        output=self.invoke('-list')
        self.assertIn('Serial Number: TEST-BEAM, Path: /dev/hidraw-test',output)
        self.assertNotIn('GLOW',output); self.assertFalse(self.commands)
    def test_status_reads_real_values(self):
        output=self.invoke('-status')
        self.assertIn('Power: Off',output); self.assertIn('Brightness: 30% (140 lm)',output)
        self.assertIn('Temperature: 2700K',output); self.assertFalse(self.commands)
    def test_percentages_keep_legacy_lumen_scale_and_power(self):
        self.invoke('-device','TEST-BEAM','-brightness','0')
        self.assertEqual(self.rows[0]['brightness_in_lumen'],30)
        self.assertFalse(self.rows[0]['is_on'])
        self.invoke('-device','TEST-BEAM','-brightness','100')
        self.assertEqual(self.rows[0]['brightness_in_lumen'],400)
    def test_combined_changes_target_one_serial_and_set_power_last(self):
        self.invoke('-device','TEST-BEAM','-on','-brightness','20','-temperature-percent','25')
        self.assertEqual([command[0] for command in self.commands],['brightness','temperature','on'])
        self.assertEqual(self.rows[0]['brightness_in_lumen'],104)
        self.assertEqual(self.rows[0]['temperature_in_kelvin'],3700)
        self.assertTrue(self.rows[0]['is_on'])
    def test_ambiguous_or_unknown_device_is_not_changed(self):
        other=copy.deepcopy(BEAM); other['serial_number']='SECOND'; self.rows.append(other)
        with self.assertRaises(RuntimeError): self.invoke('-on')
        with self.assertRaises(RuntimeError): self.invoke('-device','MISSING','-off')
        self.assertFalse(self.commands)
    def test_ignored_hardware_write_is_not_reported_as_success(self):
        self.ignore=True
        with self.assertRaisesRegex(RuntimeError,'did not confirm'): self.invoke('-device','TEST-BEAM','-on')
    def test_invalid_values_do_not_call_driver(self):
        for arguments in (('-brightness','101'),('-on','-off'),('-list','-on')):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit): self.invoke(*arguments)
        self.assertFalse(self.commands)

if __name__=='__main__': unittest.main(verbosity=2)
