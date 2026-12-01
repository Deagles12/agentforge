from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path

from .providers import discover_models
from .runtime import get_project, project_settings, service, set_project


BG = "#080a08"
FG = "#e6e9e6"
GREEN = "#31d158"
MUTED = "#8e978e"


class AgentForgeWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("AgentForge")
        self.root.geometry("1040x650")
        self.root.minsize(760, 460)
        self.root.configure(bg=BG)
        self.root.option_add("*Font", "Consolas 10")
        self.root.option_add("*Background", BG)
        self.root.option_add("*Foreground", FG)
        self.workspace: Path | None = get_project()
        self.agent = service(self.workspace) if self.workspace else None
        self._style()
        self._layout()
        self.refresh()

    def _style(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview", background=BG, foreground=FG, fieldbackground=BG, borderwidth=0, rowheight=25)
        style.configure("Treeview.Heading", background="#161a16", foreground=FG, borderwidth=0)
        style.map("Treeview", background=[("selected", "#19351f")], foreground=[("selected", "#ffffff")])
        style.configure("TCombobox", fieldbackground="#111411", background="#111411", foreground=FG, arrowcolor=GREEN)

    def _label(self, parent, text, color=FG):
        return tk.Label(parent,text=text,bg=BG,fg=color,anchor="w",font=("Consolas",10))

    def _button(self, parent, text, command):
        return tk.Button(parent,text=text,command=command,bg="#171b17",fg=FG,activebackground="#252b25",activeforeground=GREEN,relief="flat",padx=10,pady=5,bd=0)

    def _layout(self):
        top=tk.Frame(self.root,bg=BG); top.pack(fill="x",padx=12,pady=(12,8))
        self.project_label=self._label(top,"PROJECT  —  not selected",GREEN); self.project_label.pack(side="left",fill="x",expand=True)
        self._button(top,"[ open ]",self.pick_project).pack(side="left",padx=(6,0))
        self._button(top,"[ settings ]",self.settings_dialog).pack(side="left",padx=(6,0))
        metrics=tk.Frame(self.root,bg=BG); metrics.pack(fill="x",padx=12,pady=(0,8))
        self.metric_label=self._label(metrics,"queue: stopped    workers: 0/0    tokens: —    cost: —    requests remaining: not reported",MUTED); self.metric_label.pack(fill="x")
        actions=tk.Frame(self.root,bg=BG); actions.pack(fill="x",padx=12,pady=(0,8))
        self._button(actions,"[ start ]",self.start).pack(side="left")
        self._button(actions,"[ pause queue ]",self.pause).pack(side="left",padx=6)
        self._button(actions,"[ stop agents ]",self.stop).pack(side="left")
        self.status_label=self._label(actions,"● idle",GREEN); self.status_label.pack(side="right")
        split=ttk.Panedwindow(self.root,orient="vertical"); split.pack(fill="both",expand=True,padx=12,pady=(0,12))
        upper=tk.Frame(split,bg=BG); lower=tk.Frame(split,bg=BG)
        split.add(upper,weight=3); split.add(lower,weight=2)
        self._label(upper,"AGENTS / TASKS",MUTED).pack(fill="x",pady=(2,5))
        cols=("id","model","task","status")
        self.table=ttk.Treeview(upper,columns=cols,show="headings",selectmode="browse")
        for col,width,title in (("id",100,"ID"),("model",250,"MODEL"),("task",430,"TASK"),("status",110,"STATUS")):
            self.table.heading(col,text=title); self.table.column(col,width=width,anchor="w")
        self.table.pack(fill="both",expand=True)
        self.table.bind("<<TreeviewSelect>>",self.show_logs)
        self._label(lower,"AGENT LOG",MUTED).pack(fill="x",pady=(8,5))
        self.log_text=tk.Text(lower,bg=BG,fg=FG,insertbackground=FG,relief="flat",wrap="word",height=9,state="disabled",font=("Consolas",9))
        self.log_text.pack(fill="both",expand=True)

    def pick_project(self):
        path=filedialog.askdirectory(title="Select a Git project")
        if not path:return
        try:
            if self.agent:self.agent.stop()
            self.workspace=set_project(path); self.agent=service(self.workspace); self.refresh()
        except Exception as exc:messagebox.showerror("AgentForge",str(exc))

    def require_agent(self):
        if not self.workspace or not self.agent:
            messagebox.showinfo("AgentForge","Select a Git project first."); return False
        return True

    def start(self):
        if self.require_agent():self.agent.start(); self.status_label.configure(text="● running",fg=GREEN)

    def pause(self):
        if self.require_agent():self.agent.pause(); self.status_label.configure(text="● paused",fg=GREEN)

    def stop(self):
        if self.agent:self.agent.stop(); self.status_label.configure(text="● stopped",fg=MUTED)

    def settings_dialog(self):
        if not self.workspace:
            messagebox.showinfo("AgentForge","Select a Git project first."); return
        settings=project_settings(self.workspace)
        models,error=discover_models(settings.opencode_command)
        providers=sorted({m.provider for m in models if m.free})
        dialog=tk.Toplevel(self.root); dialog.title("AgentForge settings"); dialog.configure(bg=BG); dialog.resizable(False,False)
        body=tk.Frame(dialog,bg=BG); body.pack(padx=16,pady=14)
        self._label(body,"FREE PROVIDER PRIORITY",MUTED).grid(row=0,column=0,sticky="w",pady=6)
        provider=tk.StringVar(value=(settings.preferred_providers[0] if settings.preferred_providers else "opencode"))
        ttk.Combobox(body,textvariable=provider,values=providers,state="readonly",width=30).grid(row=0,column=1,sticky="ew",padx=(15,0))
        self._label(body,"PARALLEL WORKERS  (1–5)",MUTED).grid(row=1,column=0,sticky="w",pady=6)
        workers=tk.StringVar(value=str(settings.max_workers)); tk.Spinbox(body,from_=1,to=5,textvariable=workers,width=8,bg="#111411",fg=FG,buttonbackground="#222822",insertbackground=FG).grid(row=1,column=1,sticky="w",padx=(15,0))
        self._label(body,"BUDGET USD  (blank = unset)",MUTED).grid(row=2,column=0,sticky="w",pady=6)
        budget=tk.StringVar(value="" if settings.budget_usd is None else str(settings.budget_usd)); tk.Entry(body,textvariable=budget,width=12,bg="#111411",fg=FG,insertbackground=FG,relief="flat").grid(row=2,column=1,sticky="w",padx=(15,0))
        paid=tk.BooleanVar(value=settings.allow_paid); tk.Checkbutton(body,text="Allow paid models",variable=paid,bg=BG,fg=FG,selectcolor="#111411",activebackground=BG,activeforeground=FG).grid(row=3,column=1,sticky="w",padx=(15,0),pady=6)
        self._label(body,"A hard budget keeps paid models disabled; providers cannot cap each worker call.",MUTED).grid(row=4,column=0,columnspan=2,sticky="w",pady=4)
        if error:self._label(body,"OpenCode discovery: "+error,MUTED).grid(row=5,column=0,columnspan=2,sticky="w",pady=4)
        def save():
            try:
                settings.max_workers=int(workers.get()); settings.__post_init__()
                raw=budget.get().strip(); settings.budget_usd=float(raw) if raw else None
                if settings.budget_usd is not None and settings.budget_usd<0:raise ValueError("Budget must be non-negative")
                settings.allow_paid=paid.get()
                pref=provider.get()
                if pref:settings.preferred_providers=(pref,)+tuple(p for p in settings.preferred_providers if p!=pref)
                settings.save(self.workspace/".agentforge"/"settings.json")
                self.agent=service(self.workspace); dialog.destroy(); self.refresh()
            except (ValueError,TypeError) as exc:messagebox.showerror("AgentForge settings",str(exc),parent=dialog)
        self._button(body,"[ save ]",save).grid(row=6,column=1,sticky="e",pady=(12,0))

    def refresh(self):
        try:
            self.workspace=get_project() if self.workspace is None else self.workspace
            if self.workspace:
                self.project_label.configure(text="PROJECT  —  "+str(self.workspace),fg=GREEN)
                snap=service(self.workspace).store.snapshot()
                active=sum(t["status"] in {"starting","running"} for t in snap["tasks"])
                usage=snap["usage"]
                tokens=(usage["input_tokens"]+usage["output_tokens"]) if usage["input_tokens"] is not None and usage["output_tokens"] is not None else "—"
                cost=f"${usage['cost_usd']:.4f}" if usage["cost_usd"] is not None else "—"
                self.metric_label.configure(text=f"queue: {snap['queue']}    workers: {active}/{snap['max_workers']}    tokens: {tokens}    cost: {cost}    requests remaining: not reported")
                existing=set(self.table.get_children())
                visible=[t for t in snap["tasks"] if t["status"] in {"starting","running","queued"}]
                for task in visible:
                    values=(task["id"],task["model"] or "—",task["title"],task["status"])
                    if task["id"] in existing:self.table.item(task["id"],values=values);existing.remove(task["id"])
                    else:self.table.insert("","end",iid=task["id"],values=values)
                for item in existing:self.table.delete(item)
            else:self.project_label.configure(text="PROJECT  —  not selected",fg=GREEN)
        except Exception as exc:self.status_label.configure(text="● "+str(exc)[:100],fg="#ff5d5d")
        self.root.after(900,self.refresh)

    def show_logs(self,_event=None):
        selection=self.table.selection()
        if not selection or not self.workspace:return
        logs=service(self.workspace).store.logs(selection[0])
        self.log_text.configure(state="normal");self.log_text.delete("1.0","end")
        for row in reversed(logs):self.log_text.insert("end",f"{row['level']:<5} {row['message']}\n")
        self.log_text.configure(state="disabled")


def main():
    root=tk.Tk(); AgentForgeWindow(root); root.mainloop()


if __name__=="__main__":main()
