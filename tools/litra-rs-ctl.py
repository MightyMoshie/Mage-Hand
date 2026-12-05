#!/usr/bin/env python3
"""Map Mage-Hand's litra-ctl interface to litra-rs USB Beam control.

Requires litra-rs (https://github.com/timrogers/litra-rs), tested with v3.3.0.
Set LITRA_RS_BIN to its executable. Every write targets one verified serial;
read-back checks prevent an ignored hardware error from becoming success.
"""
import argparse
import json
import os
import subprocess
import sys


def run(*arguments):
    executable=os.environ.get('LITRA_RS_BIN','litra')
    result=subprocess.run([executable,*map(str,arguments)],capture_output=True,
        text=True,timeout=5,env=dict(os.environ,LITRA_DISABLE_UPDATE_CHECK='1'))
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or 'litra-rs failed').strip()[:240])
    return result.stdout


def devices():
    rows=json.loads(run('devices','--json'))
    if not isinstance(rows,list): raise ValueError('Invalid litra-rs device response')
    return [row for row in rows if isinstance(row,dict) and row.get('device_type')=='beam'
        and isinstance(row.get('serial_number'),str) and row['serial_number'] not in ('','UNKNOWN')]


def choose(rows,serial):
    matches=[row for row in rows if serial is None or row['serial_number']==serial]
    if not matches: raise RuntimeError('No accessible USB Litra Beam found; check USB and hidraw permissions.')
    if len(matches)!=1: raise RuntimeError('Multiple USB Beams found; select one with -device SERIAL.')
    return matches[0]


def percentage(value,minimum,maximum):
    return max(0,min(100,((value-minimum)*100+(maximum-minimum)//2)//(maximum-minimum)))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-list',action='store_true')
    parser.add_argument('-status',action='store_true')
    parser.add_argument('-device')
    power=parser.add_mutually_exclusive_group()
    power.add_argument('-on',action='store_true'); power.add_argument('-off',action='store_true')
    parser.add_argument('-brightness',type=int,choices=range(101),metavar='0..100')
    temperature=parser.add_mutually_exclusive_group()
    temperature.add_argument('-temperature',type=int,choices=range(2700,6501),metavar='2700..6500')
    temperature.add_argument('-temperature-percent',type=int,choices=range(101),metavar='0..100')
    args=parser.parse_args()
    changes=args.on or args.off or args.brightness is not None or args.temperature is not None or args.temperature_percent is not None
    if args.list and (changes or args.device or args.status): parser.error('-list cannot be combined with other operations')
    rows=devices()
    if args.list:
        print('Discovered Litra Beams:')
        for row in rows: print('Serial Number: '+row['serial_number']+', Path: '+row['device_path'])
        return
    row=choose(rows,args.device); serial=row['serial_number']; expected={}
    target=['--serial-number',serial]
    if args.brightness is not None:
        minimum=row['minimum_brightness_in_lumen']; maximum=row['maximum_brightness_in_lumen']
        # Match go-litra-beam: 0% is the minimum light output, not off.
        value=minimum+((maximum-minimum)*args.brightness+50)//100
        run('brightness',*target,'--value',value); expected['brightness_in_lumen']=value
    kelvin=args.temperature
    if args.temperature_percent is not None:
        kelvin=2700+(3800*args.temperature_percent+50)//100
    if kelvin is not None:
        kelvin=((kelvin+50)//100)*100
        run('temperature',*target,'--value',kelvin); expected['temperature_in_kelvin']=kelvin
    if args.on or args.off:
        run('on' if args.on else 'off',*target); expected['is_on']=args.on
    if changes:
        row=choose(devices(),serial)
        if any(row.get(key)!=value for key,value in expected.items()):
            raise RuntimeError('The light did not confirm the requested settings; read-back differs.')
    if args.status or not changes:
        brightness=percentage(row['brightness_in_lumen'],row['minimum_brightness_in_lumen'],row['maximum_brightness_in_lumen'])
        print('Serial Number: '+serial)
        print('Power: '+('On' if row['is_on'] else 'Off'))
        print(f'Brightness: {brightness}% ({row["brightness_in_lumen"]} lm)')
        print(f'Temperature: {row["temperature_in_kelvin"]}K')


if __name__=='__main__':
    try: main()
    except (OSError,RuntimeError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired) as error:
        print('Litra USB: '+str(error),file=sys.stderr); raise SystemExit(1)
