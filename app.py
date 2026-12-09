"""Windows desktop entry point. No third-party Python dependencies."""
from __future__ import annotations
import argparse
from pathlib import Path
import sys
from smallcap.core import Database, Settings, Control, InstanceLock, SetupRequired, default_data_dir


def main():
    p=argparse.ArgumentParser(description='Read-only, free-Ling, SEC-first small-cap research.')
    p.add_argument('--autostart',action='store_true')
    p.add_argument('--headless',action='store_true')
    p.add_argument('--once',action='store_true')
    p.add_argument('--demo',action='store_true',help='Offline synthetic data, separate from live research.')
    p.add_argument('--data-dir',type=Path)
    args=p.parse_args()
    root=args.data_dir or default_data_dir()
    if args.demo:
        root=root.with_name(root.name+'-demo')
    try:
        lock=InstanceLock(root)
    except SetupRequired as e:
        if args.headless:
            print(str(e),file=sys.stderr)
            return 2
        import tkinter as tk
        from tkinter import messagebox
        win=tk.Tk();win.withdraw()
        messagebox.showinfo('SmallCap Research',str(e));win.destroy()
        return 2
    db=Database(root)
    settings=Settings.read(root)
    if args.demo:
        from smallcap.demo import seed_demo
        seed_demo(db)
    if args.headless:
        if args.demo:
            print('Offline demo seeded:',root)
            lock.close()
            return 0
        from smallcap.engine import Engine
        engine=Engine(db,settings,Control(),lambda kind,data: print(f'[{kind}] {data}',flush=True) if data else None)
        try:
            engine.run(once=args.once)
        except KeyboardInterrupt:
            engine.control.stop.set()
        status=db.getmeta('engine_status',{}).get('text','')
        db.close();lock.close()
        return 1 if status.startswith(('Needs attention','Stopped safely')) else 0
    import tkinter as tk
    from smallcap.gui import App
    window=tk.Tk()
    App(window,db,settings,autostart=args.autostart,demo=args.demo)
    window.mainloop()
    # The daemon worker exits with the process. OS closes SQLite/instance locks safely.
    return 0


if __name__=='__main__':
    sys.exit(main())
