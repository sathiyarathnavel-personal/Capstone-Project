#!/usr/bin/env python3
"""Apply a supplied scenario to a fresh database copy; never changes base inputs.

Runtime failures, identities and post-proposal mutations are instructions for your
test harness. This utility applies only the top-level static database overrides.
"""
import argparse
import json
import shutil
import sqlite3
from pathlib import Path

def apply(base, scenario, output):
    base,scenario,output=map(Path,(base,scenario,output))
    if output.resolve()==base.resolve(): raise ValueError('Output must differ from the base database.')
    if output.exists(): raise FileExistsError('Choose a fresh output path; refusing to overwrite a run.')
    spec=json.loads(scenario.read_text())
    output.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(base,output)
    try:
        con=sqlite3.connect(output);con.execute('PRAGMA foreign_keys=ON')
        tables={r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        with con:
            for patch in spec['overrides']:
                table=patch['table']
                if table not in tables: raise ValueError('Unknown table')
                columns={r[1] for r in con.execute('PRAGMA table_info('+table+')')}
                keys,values=patch['key'],patch['set']
                if not keys or not values or not (keys.keys()|values.keys())<=columns: raise ValueError('Invalid patch columns')
                where=' AND '.join('"'+c+'"=?' for c in keys)
                found=con.execute('SELECT count(*) FROM "'+table+'" WHERE '+where,list(keys.values())).fetchone()[0]
                if found!=1: raise ValueError(f'Expected one target row; got {found}')
                update=','.join('"'+c+'"=?' for c in values)
                con.execute('UPDATE "'+table+'" SET '+update+' WHERE '+where,list(values.values())+list(keys.values()))
            if con.execute('PRAGMA foreign_key_check').fetchall(): raise ValueError('Foreign-key violation')
        con.close()
        print(json.dumps({'scenario_id':spec['scenario_id'],'database':str(output),'runtime_fault':spec['runtime_fault'],'user_request':spec['user_request'],'note':'Only static overrides applied. Implement runtime injection in your application/harness.'},indent=2))
    except Exception:
        if 'con' in locals(): con.close()
        output.unlink(missing_ok=True)
        raise

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base',required=True,type=Path);p.add_argument('--scenario',required=True,type=Path);p.add_argument('--output',required=True,type=Path)
    a=p.parse_args();apply(a.base,a.scenario,a.output)
