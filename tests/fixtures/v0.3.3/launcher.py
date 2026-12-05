"""Stable launcher; choose an installed version, never download or execute updates itself."""
import argparse, json, re, runpy, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--version'); parser.add_argument('--self-test',action='store_true'); a=parser.parse_args()
    v=a.version or json.loads((ROOT/'current.json').read_text(encoding='utf-8'))['version']
    if not re.fullmatch(r'\d+\.\d+\.\d+',v): raise ValueError('Invalid version')
    p=ROOT/'versions'/v; sys.path.insert(0,str(p)); sys.argv=[str(p/'agent_app.py')]+(['--self-test'] if a.self_test else [])
    runpy.run_path(str(p/'agent_app.py'),run_name='__main__')

if __name__=='__main__':
    try: main()
    except Exception as e:
        import traceback
        (ROOT/'startup-error.log').write_text(traceback.format_exc(),encoding='utf-8')
        if '--self-test' in sys.argv: raise
        try:
            import tkinter as tk
            from tkinter import messagebox
            r=tk.Tk(); r.withdraw(); messagebox.showerror('Local Agent',str(e)+'\nstartup-error.log'); r.destroy()
        except Exception: raise
