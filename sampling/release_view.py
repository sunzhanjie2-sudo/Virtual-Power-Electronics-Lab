"""Desktop reader for the release notes included with the running workbench."""

import tkinter as tk
from tkinter import ttk

from . import __version__, release_history, theme


class ReleaseWindow(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("版本与更新记录")
        self.transient(parent)
        self.geometry(
            f"{min(890, self.winfo_screenwidth() - 50)}x{min(590, self.winfo_screenheight() - 100)}"
        )
        self.minsize(560, 350)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        self.bind("<Escape>", lambda _event: self.destroy())
        self.entries = {e["version"]: e for e in release_history()}

        header = ttk.Frame(self, style="Workbench.TFrame", padding=(18, 13))
        header.grid(columnspan=2, sticky="ew")
        ttk.Label(header, text="版本与更新记录", style="WorkbenchTitle.TLabel").pack(side="left")
        ttk.Label(header, text=f"当前安装　v{__version__}", style="WorkbenchMeta.TLabel").pack(side="right")

        nav = ttk.Frame(self, style="SystemCard.TFrame")
        nav.grid(row=1, column=0, sticky="ns", padx=(10, 4), pady=10)
        self.versions = ttk.Treeview(
            nav, columns=("version", "date"), show="headings", selectmode="browse", height=5
        )
        for key, title, width in (("version", "版本", 76), ("date", "日期", 104)):
            self.versions.heading(key, text=title)
            self.versions.column(key, width=width, minwidth=width, stretch=False, anchor="center")
        nav_scroll = ttk.Scrollbar(nav, command=self.versions.yview)
        self.versions.configure(yscrollcommand=nav_scroll.set)
        nav_scroll.pack(side="right", fill="y")
        self.versions.pack(fill="both", expand=True)
        for entry in self.entries.values():
            v = entry["version"]
            self.versions.insert("", "end", iid=v, values=(f"v{v}", entry["date"]))

        article = ttk.Frame(self, style="SystemCard.TFrame", padding=(14, 10, 5, 8))
        article.grid(row=1, column=1, sticky="nsew", padx=(4, 10), pady=10)
        self.heading = tk.Label(article, bg=theme.CARD, fg=theme.INK, font=theme.font(21, True))
        self.heading.pack(anchor="w", pady=(0, 6))
        self.body = tk.Text(
            article,
            width=1,
            height=1,
            wrap="char",
            relief="flat",
            bg=theme.CARD,
            fg=theme.INK,
            font=theme.font(15),
            padx=2,
            pady=2,
            cursor="arrow",
        )
        scroll = ttk.Scrollbar(article, command=self.body.yview)
        self.body.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.body.pack(fill="both", expand=True)
        self.body.tag_configure(
            "section", font=theme.font(14, True), foreground=theme.BLUE, spacing1=7, spacing3=5
        )
        self.body.tag_configure("note", spacing2=3, spacing3=8, lmargin2=17)
        self.body.tag_configure("file", foreground=theme.MUTED, font=theme.font(13), spacing2=2, spacing3=2)
        self.versions.bind("<<TreeviewSelect>>", self.show_release)
        self.versions.selection_set(__version__)
        self.versions.focus(__version__)
        self.show_release()

    def show_release(self, _event=None):
        selected = self.versions.selection()
        if not selected:
            return
        entry = self.entries[selected[0]]
        self.heading.configure(text=f"v{entry['version']}　·　{entry['date']}")
        body = self.body
        body.configure(state="normal")
        body.delete("1.0", "end")
        body.insert("end", "基线登记\n" if entry.get("baseline") else "更新说明\n", "section")
        for note in entry["notes"]:
            body.insert("end", f"•  {note}\n", "note")
        for key, label in (("added", "新增文件"), ("modified", "修改文件"), ("removed", "删除文件")):
            paths = entry["files"][key]
            if paths:
                body.insert("end", f"{label}（{len(paths)}）\n", "section")
                body.insert("end", "\n".join(paths) + "\n", "file")
        body.yview_moveto(0)
        body.configure(state="disabled")
