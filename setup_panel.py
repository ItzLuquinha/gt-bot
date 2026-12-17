"""GT Bot Windows desktop setup. Edits a chosen SQLite database, not Discord directly."""
from pathlib import Path
import sys, json, sqlite3, os
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import config
import v4_store, security_store, studio_store, roblox_updates_store

ROOT=Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent
BG='#111111'; PANEL='#191919'; FG='#f4f4f4'; MUTED='#a5a5a5'
STAFF=config.PERMISSIONS
UTILITY=('roblox_status','manual_verify','blackticket')

def number(text, required=False):
    text=str(text).strip()
    if not text and not required: return None
    if not text.isascii() or not text.isdecimal() or not 0<int(text)<=config.MAX_SQLITE_ID: raise ValueError('Enter a valid positive Discord ID: '+text)
    return int(text)

def ids(text): return sorted({number(x,True) for x in text.replace(',',' ').split()})

def role_rows(text,permissions):
    rows={}
    for line in text.splitlines():
        if not line.strip(): continue
        rid,sep,flags=line.partition(':'); rid=number(rid,True)
        selected={p.strip() for p in flags.replace(',',' ').split()}
        if not sep or selected-set(permissions) or rid in rows: raise ValueError('Use ROLE_ID: permission, permission with unique IDs and valid permissions.')
        rows[rid]=[int(p in selected) for p in permissions]
    return rows

class SetupPanel:
    def __init__(self,root):
        self.root=root; root.title('GT Bot | Studio Setup'); root.geometry('960x720'); root.minsize(820,620); root.configure(bg=BG)
        self.path=None; self.fields={}; self.texts={}; self.platforms={}
        style=ttk.Style(root); style.theme_use('clam'); style.configure('.',background=BG,foreground=FG,fieldbackground=PANEL,font=('Segoe UI',10)); style.configure('TFrame',background=BG); style.configure('TLabel',background=BG,foreground=FG); style.configure('TButton',background='#303030',foreground=FG,padding=9); style.map('TButton',background=[('active','#474747')]); style.configure('TNotebook',background=BG,borderwidth=0); style.configure('TNotebook.Tab',background=PANEL,foreground=MUTED,padding=(13,9)); style.map('TNotebook.Tab',background=[('selected','#343434')],foreground=[('selected',FG)]); style.configure('TEntry',insertcolor=FG,fieldbackground=PANEL); style.configure('TCheckbutton',background=BG,foreground=FG); style.map('TCheckbutton',background=[('active',BG)]); style.configure('Heading.TLabel',font=('Segoe UI Semibold',22)); style.configure('Muted.TLabel',foreground=MUTED)
        top=ttk.Frame(root,padding=(24,18)); top.pack(fill='x'); head=ttk.Frame(top); head.pack(fill='x');
        try:
            asset=Path(getattr(sys,'_MEIPASS',ROOT))/'assets'/'gt_bot-avatar.png'; self.logo=tk.PhotoImage(file=str(asset)).subsample(9,9); ttk.Label(head,image=self.logo).pack(side='left',padx=(0,12))
        except (tk.TclError,OSError): pass
        ttk.Label(head,text='GT BOT   /   STUDIO SETUP',style='Heading.TLabel').pack(side='left'); ttk.Label(top,text='Single-server configuration  ·  Local database editor  ·  5.8.0',style='Muted.TLabel').pack(anchor='w',pady=(4,12)); bar=ttk.Frame(top); bar.pack(fill='x'); self.location=tk.StringVar(value='No database selected'); ttk.Label(bar,textvariable=self.location,style='Muted.TLabel').pack(side='left',fill='x',expand=True); ttk.Button(bar,text='Open database',command=self.open).pack(side='right',padx=(6,0)); ttk.Button(bar,text='New database',command=self.new).pack(side='right')
        self.tabs=ttk.Notebook(root); self.tabs.pack(fill='both',expand=True,padx=24)
        g=self.tab('Server'); self.field(g,'guild_id','Server ID (required)'); self.field(g,'log_channel_id','Moderation log channel (required)'); self.field(g,'quarantine_role_id','Quarantine role'); self.field(g,'welcome_channel_id','Welcome channel'); self.field(g,'entry_role_id','Entry role (given to new human members)'); self.multi(g,'lock_targets','Lockdown channel IDs (spaces or commas)',3)
        g=self.tab('Verification'); self.field(g,'verify_channel_id','Verification panel channel'); self.field(g,'verified_role_id','Grant role on verification'); self.field(g,'verify_remove_role_id','Remove role on verification'); self.field(g,'honeypot_channel_id','Honeypot channel'); ttk.Label(g,text='Grant and removal roles must be different and below GT Bot.\nDo not use the quarantine role.',style='Muted.TLabel').pack(anchor='w',pady=12)
        g=self.tab('Public tickets'); self.field(g,'ticket_panel_channel_id','Public panel channel'); self.field(g,'ticket_category_id','Public ticket category'); self.field(g,'ticket_log_channel_id','Private public-ticket transcript channel'); self.multi(g,'support_roles','Public support role IDs',3); self.multi(g,'ticket_log_viewer_roles','Additional trusted transcript viewer role IDs',3)
        g=self.tab('Staff tickets'); self.field(g,'staff_panel_channel_id','Staff panel channel'); self.field(g,'staff_category_id','Staff ticket category'); self.field(g,'staff_log_channel_id','Senior-only transcript channel (separate from public)'); self.multi(g,'staff_request_roles','Lower-staff requester role IDs',3); self.multi(g,'staff_support_roles','Senior staff support role IDs',3); ttk.Label(g,text='Use distinct requester and responder roles. Discord administrators bypass channel restrictions.',style='Muted.TLabel',wraplength=770).pack(anchor='w',pady=5)
        g=self.tab('Permissions'); self.multi(g,'staff_roles','Staff roles — ROLE_ID: '+', '.join(STAFF),7); self.multi(g,'utility_roles','Utility roles — ROLE_ID: '+', '.join(UTILITY),5); ttk.Label(g,text='Example: 123456789012345678: kick, mute, embed',style='Muted.TLabel').pack(anchor='w')
        g=self.tab('Logs'); self.multi(g,'log_exceptions','User IDs excluded from message edit/delete activity logs',9); ttk.Label(g,text='Moderation actions, security events and ticket transcripts remain auditable.',style='Muted.TLabel').pack(anchor='w')
        g=self.tab('Roblox'); self.field(g,'roblox_channel','Roblox announcement channel');
        for p in roblox_updates_store.PLATFORMS:
            v=tk.BooleanVar(value=True); self.platforms[p]=v; ttk.Checkbutton(g,text=p.title(),variable=v).pack(anchor='w',pady=6)
        foot=ttk.Frame(root,padding=(24,12)); foot.pack(fill='x'); self.status=tk.StringVar(value='Open your existing database or create a new one.'); ttk.Label(foot,textvariable=self.status,style='Muted.TLabel').pack(side='left',fill='x',expand=True); ttk.Button(foot,text='Export backup',command=self.export).pack(side='right',padx=5); ttk.Button(foot,text='Save configuration',command=self.save).pack(side='right')
        default=ROOT/'data'/'gt_bot.sqlite3'
        if not default.exists() and ROOT.name=='dist': default=ROOT.parent/'data'/'gt_bot.sqlite3'
        if default.exists(): self.load(default)
    def tab(self,name):
        container=ttk.Frame(self.tabs); self.tabs.add(container,text=name); canvas=tk.Canvas(container,bg=BG,highlightthickness=0); scroll=ttk.Scrollbar(container,orient='vertical',command=canvas.yview); canvas.configure(yscrollcommand=scroll.set); scroll.pack(side='right',fill='y'); canvas.pack(side='left',fill='both',expand=True); inner=ttk.Frame(canvas,padding=(22,14)); window=canvas.create_window((0,0),window=inner,anchor='nw'); inner.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all'))); canvas.bind('<Configure>',lambda e:canvas.itemconfigure(window,width=e.width)); return inner
    def field(self,parent,key,label):
        ttk.Label(parent,text=label).pack(anchor='w',pady=(7,3)); v=tk.StringVar(); self.fields[key]=v; ttk.Entry(parent,textvariable=v).pack(fill='x',ipady=5)
    def multi(self,parent,key,label,height):
        ttk.Label(parent,text=label,wraplength=780).pack(anchor='w',pady=(8,4)); t=tk.Text(parent,height=height,bg=PANEL,fg=FG,insertbackground=FG,relief='flat',font=('Consolas',10),padx=8,pady=6); t.pack(fill='x'); self.texts[key]=t
    def text(self,key): return self.texts[key].get('1.0','end').strip()
    def put(self,key,value):
        if key in self.fields:self.fields[key].set('' if value is None else str(value))
        else:self.texts[key].delete('1.0','end'); self.texts[key].insert('1.0',value or '')
    def open(self):
        p=filedialog.askopenfilename(filetypes=[('GT Bot database','*.sqlite3'),('All files','*.*')]);
        if p:self.load(Path(p))
    def new(self):
        p=filedialog.asksaveasfilename(initialfile='gt_bot.sqlite3',defaultextension='.sqlite3',filetypes=[('SQLite','*.sqlite3')]);
        if p:
            if Path(p).exists(): messagebox.showerror('Choose another file','This database already exists. Use Open database.'); return
            self.load(Path(p),new=True)
    def load(self,path,new=False):
        try:
            if not new:
                with sqlite3.connect(path) as c:
                    if c.execute('PRAGMA quick_check').fetchone()[0]!='ok' or not c.execute("SELECT 1 FROM sqlite_master WHERE name='server_settings' AND type='table'").fetchone(): raise ValueError('Not a healthy GT Bot database.')
                from state_safety import validated_backup
                validated_backup(path)
            config.initialize(path)
            self.path=path; self.location.set(str(path)); self.status.set('Database loaded. Stop the hosted bot before replacing its database.')
            st=config.get_settings(path); community=v4_store.get_community(path); sec=security_store.get_security(path); extra=studio_store.settings(path)
            for k in self.fields:
                if k=='roblox_channel':value=roblox_updates_store.get_settings(path).channel_id
                else:value=next((getattr(x,k) for x in (st,community,sec) if x is not None and hasattr(x,k)),extra.get(k))
                self.put(k,value)
            for k in ('staff_request_roles','staff_support_roles'):self.put(k,'\n'.join(map(str,sorted(extra[k]))))
            for k,fn in [('lock_targets',v4_store.list_lock_targets),('support_roles',v4_store.support_role_ids),('ticket_log_viewer_roles',v4_store.ticket_log_viewer_role_ids)]:self.put(k,'\n'.join(map(str,sorted(fn(path)))))
            self.put('staff_roles','\n'.join(f'{r.role_id}: '+', '.join(p for p in STAFF if r.permits(p)) for r in config.get_staff_roles(path).values()))
            self.put('utility_roles','\n'.join(f'{r.role_id}: '+', '.join(p for p in UTILITY if getattr(r,'can_'+p)) for r in config.get_utility_command_roles(path).values()))
            with config.connect(path) as c:self.put('log_exceptions','\n'.join(str(r[0]) for r in c.execute('SELECT user_id FROM log_exceptions WHERE guild_id=?',(st.guild_id if st else 0,))))
            for p,v in self.platforms.items():v.set(p in roblox_updates_store.get_settings(path).enabled_platforms)
        except Exception as e:
            self.path=None
            self.location.set('No database selected')
            messagebox.showerror('Cannot open database',str(e))
    def save(self):
        if not self.path:return messagebox.showerror('No database','Open or create a database first.')
        try:
            f={k:number(v.get(),k in ('guild_id','log_channel_id')) for k,v in self.fields.items()}; guild=f['guild_id']; old=config.get_settings(self.path)
            if old and old.guild_id!=guild:raise ValueError('Changing the guild of an existing database is disabled. Create a new database for another server.')
            lists={k:ids(self.text(k)) for k in ('lock_targets','support_roles','ticket_log_viewer_roles','staff_request_roles','staff_support_roles','log_exceptions')}; sr=role_rows(self.text('staff_roles'),STAFF); ur=role_rows(self.text('utility_roles'),UTILITY)
            if any(guild in lists[k] for k in ('support_roles','ticket_log_viewer_roles','staff_request_roles','staff_support_roles')):raise ValueError('@everyone cannot be a ticket staff or viewer role.')
            for k in ('verified_role_id','verify_remove_role_id','entry_role_id'):
                if f[k] and f[k] in (guild,f['quarantine_role_id']):raise ValueError('Entry/verification roles cannot be @everyone or Quarantine.')
            if f['verified_role_id'] and f['verified_role_id']==f['verify_remove_role_id']:raise ValueError('Verification grant and removal roles must differ.')
            if f['verify_channel_id'] and f['verify_channel_id']==f['honeypot_channel_id']:raise ValueError('Verification and honeypot channels must differ.')
            if f['staff_panel_channel_id']:
                if not all([f['staff_category_id'],f['staff_log_channel_id'],lists['staff_request_roles'],lists['staff_support_roles']]):raise ValueError('Complete all staff ticket fields before enabling the panel.')
                if set(lists['staff_request_roles']) & set(lists['staff_support_roles']):raise ValueError('Staff requester and senior roles must differ.')
                if f['staff_panel_channel_id']==f['ticket_panel_channel_id'] or f['staff_log_channel_id']==f['ticket_log_channel_id']:raise ValueError('Use separate staff and public panel and transcript channels.')
            from state_safety import validated_backup
            validated_backup(self.path)
            with config.connect(self.path) as c:
                c.execute('INSERT INTO server_settings(singleton,guild_id,log_channel_id,quarantine_role_id) VALUES(1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET log_channel_id=excluded.log_channel_id,quarantine_role_id=excluded.quarantine_role_id',(guild,f['log_channel_id'],f['quarantine_role_id']))
                c.execute('UPDATE community_settings SET ticket_panel_message_id=CASE WHEN ticket_panel_channel_id IS ? THEN ticket_panel_message_id ELSE NULL END,welcome_channel_id=?,ticket_panel_channel_id=?,ticket_category_id=?,ticket_log_channel_id=? WHERE singleton=1',(f['ticket_panel_channel_id'],f['welcome_channel_id'],f['ticket_panel_channel_id'],f['ticket_category_id'],f['ticket_log_channel_id']))
                c.execute('UPDATE security_settings SET verify_panel_message_id=CASE WHEN verify_channel_id IS ? THEN verify_panel_message_id ELSE NULL END,honeypot_warning_message_id=CASE WHEN honeypot_channel_id IS ? THEN honeypot_warning_message_id ELSE NULL END,verify_channel_id=?,verified_role_id=?,honeypot_channel_id=? WHERE singleton=1',(f['verify_channel_id'],f['honeypot_channel_id'],f['verify_channel_id'],f['verified_role_id'],f['honeypot_channel_id']))
                keys=('entry_role_id','verify_remove_role_id','staff_panel_channel_id','staff_category_id','staff_log_channel_id'); c.execute('UPDATE studio_settings SET staff_panel_message_id=CASE WHEN staff_panel_channel_id IS ? THEN staff_panel_message_id ELSE NULL END,'+','.join(k+'=?' for k in keys)+',staff_request_roles=?,staff_support_roles=? WHERE singleton=1',(f['staff_panel_channel_id'],*(f[k] for k in keys),json.dumps(lists['staff_request_roles']),json.dumps(lists['staff_support_roles'])))
                for table,col in [('lock_targets','channel_id'),('support_roles','role_id'),('ticket_log_viewer_roles','role_id')]:
                    if table=='lock_targets':
                        active={r[0] for r in c.execute('SELECT channel_id FROM lockdowns')}
                        if active-set(lists[table]):raise ValueError('Unlock active lockdown channels before removing them.')
                    c.execute(f'DELETE FROM {table}'); c.executemany(f'INSERT INTO {table}({col}) VALUES(?)',[(i,) for i in lists[table]])
                for table,flags,rows in [('staff_roles',STAFF,sr),('utility_command_roles',UTILITY,ur)]:
                    c.execute(f'DELETE FROM {table}'); c.executemany(f'INSERT INTO {table}(role_id,'+','.join('can_'+p for p in flags)+') VALUES('+','.join('?' for _ in range(len(flags)+1))+')',[(rid,*vals) for rid,vals in rows.items()])
                c.execute('DELETE FROM log_exceptions WHERE guild_id=?',(guild,)); c.executemany('INSERT INTO log_exceptions(guild_id,user_id) VALUES(?,?)',[(guild,u) for u in lists['log_exceptions']])
                # Update tracker settings without replacing its recorded history.
                c.execute('UPDATE roblox_update_settings SET channel_id=? WHERE singleton=1',(f['roblox_channel'],)); c.executemany('UPDATE roblox_update_platforms SET enabled=? WHERE platform=?',[(int(v.get()),p) for p,v in self.platforms.items()])
            self.status.set('Saved successfully. Restart GT Bot to apply startup-only settings.'); messagebox.showinfo('Saved','Configuration saved to '+str(self.path))
        except Exception as e:messagebox.showerror('Cannot save',str(e))
    def export(self):
        if not self.path:return
        p=filedialog.asksaveasfilename(initialfile='gt_bot.sqlite3',defaultextension='.sqlite3');
        if not p:return
        if Path(p).resolve()==self.path.resolve():return messagebox.showerror('Choose another file','Export cannot overwrite the open database.')
        try:
            with sqlite3.connect(self.path) as a,sqlite3.connect(p) as b:a.backup(b)
            messagebox.showinfo('Exported','Consistent SQLite snapshot saved. Upload only with the hosted bot stopped.')
        except Exception as e:messagebox.showerror('Export failed',str(e))

def main():
    root=tk.Tk(); SetupPanel(root); root.mainloop()

if __name__=='__main__':main()
