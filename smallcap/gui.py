from __future__ import annotations
import json
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import webbrowser
from .core import Control, Settings, SetupRequired
from .engine import Engine, export_database, report_text

BG='#0e1421'
PANEL='#182132'
INK='#e9eef7'
MUTED='#9baac0'
ACCENT='#51d1b0'


def dollars(n):
    if n is None:
        return '?'
    if abs(n)>=1e9:
        return f'${n/1e9:,.2f}B'
    if abs(n)>=1e6:
        return f'${n/1e6:,.1f}M'
    return f'${n:,.0f}'


class App:
    def __init__(self,root,db,settings,autostart=False,demo=False):
        self.root,self.db,self.settings,self.demo=root,db,settings,demo
        self.events=queue.Queue()
        self.worker=None
        self.control=None
        self.last_refresh=0
        self.dirty=True
        self.selected=None
        self.selected_sources=[]
        self.search_job=None
        self.root.title('SmallCap Research'+(' | OFFLINE DEMO' if demo else ''))
        self.root.geometry('1390x870')
        self.root.minsize(1060,700)
        self.root.configure(bg=BG)
        self.style()
        self.build()
        self.root.protocol('WM_DELETE_WINDOW',self.close)
        self.refresh()
        self.root.after(150,self.pump)
        if autostart and not demo:
            self.root.after(650,self.start)

    def style(self):
        s=ttk.Style()
        s.theme_use('clam')
        s.configure('.',background=BG,foreground=INK,font=('Segoe UI',10))
        s.configure('TFrame',background=BG)
        s.configure('Panel.TFrame',background=PANEL)
        s.configure('TLabel',background=BG,foreground=INK)
        s.configure('Muted.TLabel',foreground=MUTED)
        s.configure('Title.TLabel',font=('Segoe UI',25,'bold'))
        s.configure('Brand.TLabel',font=('Segoe UI',10,'bold'),foreground=ACCENT)
        s.configure('TButton',background=PANEL,foreground=INK,padding=(14,9),borderwidth=0)
        s.map('TButton',background=[('active','#2b3d54')])
        s.configure('Start.TButton',background=ACCENT,foreground=BG,font=('Segoe UI',11,'bold'))
        s.map('Start.TButton',background=[('active','#72e2c4'),('disabled','#304745')])
        s.configure('TNotebook',background=BG,borderwidth=0)
        s.configure('TNotebook.Tab',background=PANEL,foreground=MUTED,padding=(18,11))
        s.map('TNotebook.Tab',background=[('selected','#26364b')],foreground=[('selected',INK)])
        s.configure('Treeview',background=PANEL,fieldbackground=PANEL,foreground=INK,rowheight=30,borderwidth=0)
        s.configure('Treeview.Heading',background='#243148',foreground=MUTED,padding=7,font=('Segoe UI',9,'bold'))
        s.map('Treeview',background=[('selected','#2f5365')])
        s.configure('TEntry',fieldbackground=PANEL,foreground=INK,insertcolor=INK,padding=8)
        s.configure('TSpinbox',fieldbackground=PANEL,foreground=INK,arrowcolor=INK,padding=6)
        s.configure('TCombobox',fieldbackground=PANEL,background=PANEL,foreground=INK,arrowcolor=INK,padding=6)
        s.map('TCombobox',fieldbackground=[('readonly',PANEL)],foreground=[('readonly',INK)])
        s.configure('TCheckbutton',background=BG,foreground=INK)
        s.map('TCheckbutton',background=[('active',BG)])
        s.configure('Horizontal.TProgressbar',background=ACCENT,troughcolor=PANEL,borderwidth=0)

    def text_area(self,parent):
        frame=ttk.Frame(parent)
        text=tk.Text(frame,wrap='word',bg=PANEL,fg=INK,insertbackground=INK,
                     relief='flat',padx=18,pady=16,font=('Consolas',10),spacing1=3,spacing3=4)
        scroll=ttk.Scrollbar(frame,orient='vertical',command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side='left',fill='both',expand=True)
        scroll.pack(side='right',fill='y')
        return frame,text

    @staticmethod
    def set_text(widget,text):
        widget.configure(state='normal')
        widget.delete('1.0','end')
        widget.insert('1.0',text)
        widget.configure(state='disabled')

    def build(self):
        outer=ttk.Frame(self.root,padding=22)
        outer.pack(fill='both',expand=True)
        top=ttk.Frame(outer)
        top.pack(fill='x')
        left=ttk.Frame(top)
        left.pack(side='left')
        ttk.Label(left,text='SMALLCAP / RESEARCH',style='Brand.TLabel').pack(anchor='w')
        ttk.Label(left,text='US companies. One research queue.',style='Title.TLabel').pack(anchor='w',pady=(7,3))
        subtitle='OFFLINE DEMO / SYNTHETIC DATA / NO NETWORK CALLS' if self.demo else 'SEC-first evidence  |  <$1B vendor market cap  |  Exact free Ling endpoint  |  No trading'
        ttk.Label(left,text=subtitle,style='Muted.TLabel').pack(anchor='w')
        actions=ttk.Frame(top)
        actions.pack(side='right')
        self.start_button=ttk.Button(actions,text='Start / Resume',style='Start.TButton',command=self.start)
        self.start_button.grid(row=0,column=0,padx=4)
        self.pause_button=ttk.Button(actions,text='Pause',command=self.pause,state='disabled')
        self.pause_button.grid(row=0,column=1,padx=4)
        ttk.Button(actions,text='Export',command=self.export).grid(row=1,column=0,padx=4,pady=7,sticky='ew')
        ttk.Button(actions,text='Data folder',command=self.open_folder).grid(row=1,column=1,padx=4,pady=7,sticky='ew')
        self.status_var=tk.StringVar(value='Offline demo. All companies and figures below are synthetic.' if self.demo else 'Ready. Click Start to build the universe and begin research.')
        ttk.Label(outer,textvariable=self.status_var,wraplength=1280).pack(fill='x',pady=(20,9))
        self.progress=ttk.Progressbar(outer,mode='indeterminate')
        self.progress.pack(fill='x')
        self.stats_var=tk.StringVar(value='No scan yet.')
        ttk.Label(outer,textvariable=self.stats_var,style='Muted.TLabel').pack(anchor='w',pady=(9,15))
        self.tabs=ttk.Notebook(outer)
        self.tabs.pack(fill='both',expand=True)
        self.company_tab=ttk.Frame(self.tabs,padding=(0,14))
        self.research_tab=ttk.Frame(self.tabs,padding=(0,12))
        self.coverage_tab=ttk.Frame(self.tabs,padding=(0,12))
        self.activity_tab=ttk.Frame(self.tabs,padding=(0,12))
        self.settings_tab=ttk.Frame(self.tabs,padding=(12,18))
        for tab,title in ((self.company_tab,'Companies'),(self.research_tab,'Research memo'),(self.coverage_tab,'Coverage'),(self.activity_tab,'Activity'),(self.settings_tab,'Settings')):
            self.tabs.add(tab,text=title)
        filters=ttk.Frame(self.company_tab)
        filters.pack(fill='x',pady=(0,12))
        ttk.Label(filters,text='Search').pack(side='left',padx=(0,8))
        self.search_var=tk.StringVar()
        ent=ttk.Entry(filters,textvariable=self.search_var,width=30)
        ent.pack(side='left',fill='x',expand=True)
        self.search_var.trace_add('write',lambda *_:self.schedule_filter())
        self.status_filter=tk.StringVar(value='All active')
        status=ttk.Combobox(filters,textvariable=self.status_filter,state='readonly',width=16,
                           values=['All active','Screened','Deep research','Needs attention','No report yet'])
        status.pack(side='left',padx=12)
        status.bind('<<ComboboxSelected>>',lambda e:self.refresh_companies())
        self.positive=tk.BooleanVar(value=False)
        self.cashrich=tk.BooleanVar(value=False)
        ttk.Checkbutton(filters,text='Positive FCF',variable=self.positive,command=self.refresh_companies).pack(side='left',padx=5)
        ttk.Checkbutton(filters,text='Cash >35% of cap',variable=self.cashrich,command=self.refresh_companies).pack(side='left',padx=5)
        columns=('symbol','name','market_cap','priority','status','report_date')
        tableframe=ttk.Frame(self.company_tab)
        tableframe.pack(fill='both',expand=True)
        self.tree=ttk.Treeview(tableframe,columns=columns,show='headings',selectmode='browse')
        labels={'symbol':'TICKER','name':'ISSUER','market_cap':'MARKET CAP','priority':'RESEARCH PRIORITY','status':'STATUS','report_date':'REPORT AS OF'}
        widths={'symbol':95,'name':390,'market_cap':120,'priority':160,'status':160,'report_date':150}
        for c in columns:
            self.tree.heading(c,text=labels[c],command=lambda key=c:self.sort_tree(key))
            self.tree.column(c,width=widths[c],minwidth=70,anchor='w' if c in ('symbol','name','status','report_date') else 'e')
        ys=ttk.Scrollbar(tableframe,orient='vertical',command=self.tree.yview)
        self.tree.configure(yscrollcommand=ys.set)
        self.tree.pack(side='left',fill='both',expand=True)
        ys.pack(side='right',fill='y')
        self.tree.bind('<Double-1>',self.show_selected)
        self.tree.bind('<Return>',self.show_selected)
        ttk.Label(self.company_tab,text='Double-click an issuer to open its sourced memo. Priority measures research interest, not expected return. Missing values are not zero.',style='Muted.TLabel').pack(anchor='w',pady=10)
        # Research text plus a native source reader.
        research_split=ttk.Panedwindow(self.research_tab,orient='horizontal')
        research_split.pack(fill='both',expand=True)
        frame,self.memo=self.text_area(research_split)
        research_split.add(frame,weight=3)
        side=ttk.Frame(research_split)
        research_split.add(side,weight=2)
        ttk.Label(side,text='RETRIEVED EVIDENCE',style='Brand.TLabel').pack(anchor='w',padx=12,pady=8)
        self.source_tree=ttk.Treeview(side,columns=('id','title'),show='headings',height=6,selectmode='browse')
        self.source_tree.heading('id',text='ID')
        self.source_tree.heading('title',text='SOURCE')
        self.source_tree.column('id',width=135)
        self.source_tree.column('title',width=210)
        self.source_tree.pack(fill='x',padx=10)
        self.source_tree.bind('<<TreeviewSelect>>',self.show_source)
        ttk.Button(side,text='Open original source',command=self.open_source).pack(anchor='w',padx=10,pady=8)
        sf,self.source_text=self.text_area(side)
        sf.pack(fill='both',expand=True,padx=10)
        self.set_text(self.memo,'Select a company from the Companies tab. Research and quotes will appear here after screening.')
        cf,self.coverage_text=self.text_area(self.coverage_tab)
        cf.pack(fill='both',expand=True)
        af,self.activity=self.text_area(self.activity_tab)
        af.pack(fill='both',expand=True)
        self.build_settings()

    def build_settings(self):
        p=self.settings_tab
        ttk.Label(p,text='One-time setup',font=('Segoe UI',17,'bold')).pack(anchor='w')
        ttk.Label(p,text='SEC contact email. Used only in the SEC HTTP request header, never in model prompts.',style='Muted.TLabel').pack(anchor='w',pady=(14,6))
        self.contact_var=tk.StringVar(value=self.settings.sec_contact)
        ttk.Entry(p,textvariable=self.contact_var,width=60).pack(anchor='w',fill='x')
        self.daily_var=tk.BooleanVar(value=self.settings.auto_daily)
        self.bulk_var=tk.BooleanVar(value=self.settings.bulk_initial)
        self.key_var=tk.BooleanVar(value=self.settings.allow_existing_opencode_key)
        ttk.Checkbutton(p,text='Refresh daily while the app remains open. Closing the app stops monitoring.',variable=self.daily_var).pack(anchor='w',pady=(18,8))
        ttk.Checkbutton(p,text='Use initial SEC bulk archives when enough disk space is available (can require many GB).',variable=self.bulk_var).pack(anchor='w',pady=8)
        ttk.Checkbutton(p,text='Allow my saved OpenCode Zen API key ONLY if public access is denied. Still use the free Ling model only.',variable=self.key_var).pack(anchor='w',pady=8)
        ttk.Label(p,text='Default public access does not read your OpenCode credentials or attach a billing account.',style='Muted.TLabel').pack(anchor='w',pady=(0,10))
        row=ttk.Frame(p)
        row.pack(fill='x',pady=12)
        ttk.Label(row,text='Deep research').pack(side='left',padx=(0,10))
        self.deep_var=tk.StringVar(value='Every screened issuer' if self.settings.deep_mode=='all' else 'Priority issuers')
        ttk.Combobox(row,textvariable=self.deep_var,state='readonly',values=['Priority issuers','Every screened issuer'],width=25).pack(side='left')
        ttk.Label(row,text='   Priority threshold').pack(side='left')
        self.threshold_var=tk.StringVar(value=str(self.settings.deep_threshold))
        ttk.Spinbox(row,from_=0,to=100,textvariable=self.threshold_var,width=6).pack(side='left',padx=8)
        ttk.Button(p,text='Save settings',style='Start.TButton',command=self.save_settings).pack(anchor='w',pady=10)
        note=('Safety and scope\n\n'
              'All eligible mapped issuers receive a screening pass. Priority issuers receive additional SEC retrieval, investigation and an audit.\n'
              'No automatic paid fallback, no trades, no account rotation, no browser automation, and no arbitrary model-executed code.\n'
              'OpenCode may use free-Ling prompts/completions to improve the model. Only public filings and generated research are submitted.\n'
              'OTC is outside this exchange-directory universe. Unknown caps, fund classifications and CIK conflicts remain visible.\n'
              'External news coverage, full transcript retrieval and scanned/PDF exhibit parsing are not included.\n'
              'If a source blocks access or its schema changes, the app shows the problem instead of manufacturing results.')
        note_frame,note_text=self.text_area(p)
        note_text.configure(font=('Segoe UI',9),height=6,padx=12,pady=10)
        note_frame.pack(fill='both',expand=True,pady=(12,0))
        self.set_text(note_text,note)

    def save_settings(self,silent=False):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo('Pause first','Pause the research worker before changing settings.')
            return False
        try:
            threshold=int(self.threshold_var.get())
            if not 0<=threshold<=100:
                raise ValueError()
            s=Settings.read(self.db.root)
            s.sec_contact=self.contact_var.get().strip()
            if s.sec_contact:
                _=s.sec_agent
            s.auto_daily=self.daily_var.get()
            s.bulk_initial=self.bulk_var.get()
            s.allow_existing_opencode_key=self.key_var.get()
            s.deep_mode='all' if self.deep_var.get()=='Every screened issuer' else 'priority'
            s.deep_threshold=threshold
            s.save(self.db.root)
            self.settings=s
        except (ValueError,SetupRequired) as e:
            messagebox.showerror('Settings',str(e) or 'Priority threshold must be an integer from 0 to 100.')
            return False
        if not silent:
            self.status_var.set('Settings saved. Start will resume the queue.')
        return True

    def start(self):
        if self.demo:
            ids=self.tree.get_children()
            if ids:
                self.tree.selection_set(ids[0])
                self.show_selected()
            self.status_var.set('Offline demo only. All displayed companies and research are synthetic fixtures.')
            return
        if self.worker and self.worker.is_alive():
            return
        if not self.save_settings(silent=True):
            return
        try:
            _=self.settings.sec_agent
        except SetupRequired:
            self.tabs.select(self.settings_tab)
            self.status_var.set('One-time setup: enter your SEC contact email in Settings, then click Start.')
            return
        self.control=Control()
        engine=Engine(self.db,self.settings,self.control,lambda kind,data:self.events.put((kind,data)))
        self.worker=threading.Thread(target=engine.run,daemon=True,name='research-worker')
        self.worker.start()
        self.start_button.configure(state='disabled')
        self.pause_button.configure(state='normal')
        self.progress.start(12)

    def pause(self):
        if self.control:
            self.control.stop.set()
            self.status_var.set('Pausing after the in-flight network request. Completed stages are already saved.')
            self.pause_button.configure(state='disabled')

    def pump(self):
        try:
            while True:
                kind,data=self.events.get_nowait()
                if kind=='status':
                    self.status_var.set(data)
                elif kind=='log':
                    self.dirty=True
                elif kind=='refresh':
                    self.dirty=True
                elif kind=='attention':
                    self.tabs.select(self.activity_tab)
                elif kind=='finished':
                    self.progress.stop()
                    self.start_button.configure(state='normal')
                    self.pause_button.configure(state='disabled')
                    self.dirty=True
        except queue.Empty:
            pass
        if self.dirty and time.monotonic()-self.last_refresh>2:
            self.refresh()
        self.root.after(150,self.pump)

    def schedule_filter(self):
        if self.search_job:
            self.root.after_cancel(self.search_job)
        self.search_job=self.root.after(350,self.refresh_companies)

    def refresh_companies(self):
        self.search_job=None
        q=self.search_var.get().strip()
        sql='''SELECT c.cik,c.symbol,c.name,c.market_cap,c.status,c.priority,c.last_report,
          json_extract(c.metrics,'$.metrics.fcf_ttm.value') fcf,
          json_extract(c.metrics,'$.metrics.cash_to_market_cap.value') cash_ratio
          FROM companies c WHERE c.active=1'''
        params=[]
        if q:
            sql+=' AND (c.symbol LIKE ? OR c.name LIKE ? OR EXISTS (SELECT 1 FROM reports r WHERE r.id=(SELECT max(id) FROM reports WHERE cik=c.cik) AND r.document LIKE ?))'
            params += ['%'+q+'%']*3
        rows=self.db.rows(sql+' ORDER BY c.priority DESC,c.symbol',params)
        selection=self.tree.selection()
        y=self.tree.yview()[0] if self.tree.get_children() else 0
        self.tree.delete(*self.tree.get_children())
        shown=0
        for c in rows:
            f=self.status_filter.get()
            if f=='Screened' and not c['status'].startswith('screened'):
                continue
            if f=='Deep research' and not c['status'].startswith('deep'):
                continue
            if f=='Needs attention' and not (c['status'] in ('error','paused') or 'flags' in c['status']):
                continue
            if f=='No report yet' and c['last_report']:
                continue
            if self.positive.get() and (c['fcf'] is None or c['fcf']<=0):
                continue
            if self.cashrich.get() and (c['cash_ratio'] is None or c['cash_ratio']<=0.35):
                continue
            self.tree.insert('', 'end', iid=str(c['cik']), values=(c['symbol'],c['name'],dollars(c['market_cap']),
                             c['priority'] if c['last_report'] else '',c['status'],c['last_report'][:16].replace('T',' ')))
            shown+=1
        if selection and self.tree.exists(selection[0]):
            self.tree.selection_set(selection[0])
        if shown:
            self.tree.yview_moveto(y)

    def refresh(self):
        self.refresh_companies()
        stats=self.db.rows('SELECT status,count(*) n FROM companies WHERE active=1 GROUP BY status')
        counts={s['status']:s['n'] for s in stats}
        total=sum(counts.values())
        researched=sum(v for k,v in counts.items() if k.startswith(('screened','deep')))
        deep=sum(v for k,v in counts.items() if k.startswith('deep'))
        coverage=self.db.getmeta('coverage',{})
        unresolved=coverage.get('security_counts',{}).get('unresolved',0)
        usage=self.db.rows('SELECT count(*) n,sum(input_tokens) i,sum(output_tokens) o FROM usage')[0]
        self.stats_var.set(f'{total:,} active candidate issuers   /   {researched:,} screened   /   {deep:,} deep memos   /   {unresolved:,} unresolved securities   /   {usage["n"]:,} model calls')
        content={'scope':'US exchange-listed candidate issuers below $1B vendor market cap. OTC excluded.',
                 'last_successful_universe':self.db.getmeta('universe_refreshed'),
                 'last_completed_pass':self.db.getmeta('last_completed_pass'),'company_states':counts,
                 'model_guard':self.db.getmeta('free_model_check'),'universe':coverage}
        self.set_text(self.coverage_text,json.dumps(content,indent=2,ensure_ascii=False))
        events=self.db.rows('SELECT ts,message FROM events ORDER BY id DESC LIMIT 500')
        self.set_text(self.activity,'\n'.join(f'{e["ts"]}  {e["message"]}' for e in reversed(events)) or 'No activity yet. Start opens the live research queue.')
        self.activity.see('end')
        self.last_refresh=time.monotonic()
        self.dirty=False

    def sort_tree(self,key):
        items=[(self.tree.set(i,key),i) for i in self.tree.get_children()]
        def cast(pair):
            text=pair[0]
            if key=='priority':
                return float(text or -1)
            if key=='market_cap':
                from .universe import number
                return number(text) or -1
            return text.lower()
        reverse=not getattr(self,'sort_reverse',False)
        self.sort_reverse=reverse
        for pos,(_,iid) in enumerate(sorted(items,key=cast,reverse=reverse)):
            self.tree.move(iid,'',pos)

    def show_selected(self,event=None):
        chosen=self.tree.selection()
        if not chosen:
            return
        self.selected=int(chosen[0])
        rows=self.db.rows('SELECT * FROM reports WHERE cik=? ORDER BY id DESC LIMIT 1',(self.selected,))
        self.tabs.select(self.research_tab)
        self.source_tree.delete(*self.source_tree.get_children())
        self.selected_sources=[]
        if not rows:
            c=self.db.rows('SELECT symbol,status,stage,error FROM companies WHERE cik=?',(self.selected,))[0]
            self.set_text(self.memo,json.dumps(c,indent=2)+'\n\nNo completed memo yet. Check Activity for the current research stage.')
            return
        r=rows[0]
        doc,sources,audit=json.loads(r['document']),json.loads(r['sources']),json.loads(r['audit'])
        self.set_text(self.memo,report_text(doc,sources,audit))
        self.selected_sources=sources
        for i,s in enumerate(sources):
            self.source_tree.insert('','end',iid=str(i),values=(s['id'],s.get('title','')))
        if sources:
            self.source_tree.selection_set('0')
            self.show_source()

    def show_source(self,event=None):
        ids=self.source_tree.selection()
        if ids:
            s=self.selected_sources[int(ids[0])]
            self.set_text(self.source_text,f'{s["id"]}\n{s.get("title","")}\n{s["url"]}\n\n{s["text"]}')

    def open_source(self):
        ids=self.source_tree.selection()
        if ids:
            url=self.selected_sources[int(ids[0])]['url']
            from urllib.parse import urlparse
            p=urlparse(url)
            if p.scheme=='https' and p.hostname in ('www.sec.gov','data.sec.gov','www.nasdaq.com','opencode.ai'):
                webbrowser.open(url)

    def open_folder(self):
        self.db.root.mkdir(parents=True,exist_ok=True)
        if os.name=='nt':
            os.startfile(self.db.root)
        else:
            webbrowser.open(self.db.root.as_uri())

    def export(self):
        folder=filedialog.askdirectory(title='Choose an export folder',initialdir=str(self.db.root))
        if folder:
            try:
                path=export_database(self.db,Path(folder)/('smallcap-export-'+time.strftime('%Y%m%d-%H%M%S')))
                self.status_var.set('Export saved: '+str(path))
            except Exception as e:
                messagebox.showerror('Export',str(e))

    def close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askokcancel('Pause and close','Close the app and stop research? Completed work is saved. An unfinished network/model request may need to be retried on the next start.'):
                return
            self.control.stop.set()
        self.root.destroy()

