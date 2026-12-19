"""Search and arrange traces without modifying the running controller."""

from collections import Counter
import tkinter as tk
from tkinter import ttk, simpledialog, messagebox
from . import theme
from .bench_scope import PALETTE
from .signal_catalog import CATEGORY, MAX_LANES, entries
from .theme import BLUE, INK, MUTED, LINE

NAVY = "#11263e"
TEAL = "#007967"
LIGHT = "#f1f6fc"
ACTIVE = "#dcecff"
RED = "#b44224"


class Library(tk.Toplevel):
    def __init__(self, bench, query=""):
        super().__init__(bench)
        self.b = bench
        self.tr = bench.trial
        self.items = entries(self.tr)
        self.picked = list(dict.fromkeys(bench.keys))
        self.dual = "dsp" in self.tr.cfg
        self.category = ""
        self.current = self.picked[0] if self.picked else None
        self.search = tk.StringVar(self, query)
        self.title("信号库  ·  配置波形")
        self.transient(bench.app.root)
        width = min(1270, self.winfo_screenwidth() - 48)
        height = min(770, self.winfo_screenheight() - 100)
        self.geometry(
            f"{width}x{height}+{max(0, (self.winfo_screenwidth() - width) // 2)}+{max(0, (self.winfo_screenheight() - height) // 2 - 18)}"
        )
        self.minsize(min(990, width), min(570, height))
        self.size = min(bench.app.font_size, 17 if width >= 1200 else 15)
        self.configure(bg=LINE)
        top = tk.Frame(self, bg=NAVY, padx=16, pady=12)
        top.pack(fill="x")
        self.label(top, "信号库", 5, "white", True).pack(side="left")
        mode = "双 DSP" if self.dual else "电池桥 MCU" if "mcu" in self.tr.cfg else "快速模式"
        self.label(
            top,
            f"{mode}    ·    {len(self.items)} 路    ·    游标 {self.tr.tick / 10:,.1f} ms",
            0,
            "#c5d9ee",
        ).pack(side="left", padx=21)
        if self.dual:
            self.label(top, "整机记录间隔   0.1 ms", -1, "#a0dcd7").pack(side="right")
        else:
            self.action(top, "启用双 DSP 查看完整采样链", self.upgrade, primary=True, side="right")
        bar = tk.Frame(self, bg="white", padx=14, pady=9)
        bar.pack(fill="x", pady=(0, 1))
        self.label(bar, "搜索", 0, INK, True).pack(side="left", padx=(2, 10))
        self.box = ttk.Entry(bar, textvariable=self.search, font=theme.font(self.size + 1), width=24)
        self.box.pack(side="left", ipady=3, fill="x", expand=True)
        self.action(bar, "清除", lambda: self.search.set(""))
        self.label(bar, "快捷查找", -1, MUTED).pack(side="left", padx=(14, 7))
        for word in ("电网", "IINV", "VBUS", "GPIO", "PWM"):
            self.action(bar, word, lambda tag=word: self.search.set(tag), color=BLUE, bg=LIGHT)
        foot = tk.Frame(self, bg="white", padx=12, pady=10)
        foot.pack(side="bottom", fill="x", pady=(1, 0))
        self.apply_button = self.action(foot, "显示波形", self.apply, primary=True, side="right")
        self.action(foot, "取消", self.destroy, side="right")
        self.msg = self.label(foot, "", -1, MUTED)
        self.msg.pack(side="left", fill="x", expand=True, padx=5)
        main = tk.Frame(self, bg=LINE)
        main.pack(fill="both", expand=True)
        sidebar = tk.Frame(main, bg=LIGHT, width=199)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        self.groups = {}
        sidebar.columnconfigure(0, weight=1)
        sidebar.grid_propagate(False)
        for index, name in enumerate(("", *CATEGORY)):
            sidebar.rowconfigure(index, weight=1, uniform="category")
            row = tk.Frame(sidebar, bg=LIGHT, cursor="hand2")
            row.grid(row=index, column=0, sticky="nsew")
            left = self.label(row, name or "全部信号", 0, INK)
            left.pack(side="left", padx=(14, 1))
            num = self.label(row, "", -1, MUTED)
            num.pack(side="right", padx=(1, 12))
            self.groups[name] = (row, left, num)
            for w in (row, left, num):
                w.bind("<Button-1>", lambda _, s=name: self.group(s))
        side = tk.Frame(main, bg="white", width=264)
        side.pack(side="right", fill="y", padx=(1, 0))
        side.pack_propagate(False)
        tools = tk.Frame(side, bg="white", padx=8, pady=6)
        tools.pack(fill="x")
        self.count = self.label(tools, "", 0, INK, True)
        self.count.pack(side="left", padx=6)
        self.action(tools, "清空", self.clear, side="right")
        self.stack = tk.Frame(side, bg="white")
        self.stack.pack(fill="both", expand=True, padx=8)
        self.selected = []
        for i, color in enumerate(PALETTE):
            cell = tk.Frame(self.stack, bg=LIGHT, cursor="hand2")
            cell.pack(fill="both", expand=True, pady=1)
            num = self.label(cell, str(i + 1), 1, color, True)
            num.pack(side="left", padx=(8, 6))
            remove = self.label(cell, "×", 4, MUTED)
            remove.pack(side="right", padx=(2, 7))
            remove.bind("<Button-1>", lambda e, n=i: self.remove(n))
            name = self.label(cell, "", -1, INK, True)
            name.configure(width=1)
            name.pack(side="left", fill="x", expand=True)
            self.selected.append((cell, num, name, remove))
            for w in (cell, num, name):
                w.bind("<Button-1>", lambda e, n=i: self.focus_picked(n))
        swap = tk.Frame(side, bg="white", pady=7)
        swap.pack()
        self.action(swap, "↑ 上移", lambda: self.move(-1))
        self.action(swap, "↓ 下移", lambda: self.move(1))
        self.action(swap, "移除", self.remove_current)
        save = tk.Frame(side, bg=LIGHT, pady=8)
        save.pack(fill="x")
        self.action(save, "保存为本次会话组合", self.remember, side="top", color=BLUE)
        center = tk.Frame(main, bg="white")
        center.pack(side="left", fill="both", expand=True, padx=(1, 0))
        props = tk.Frame(center, bg="#eff8f7", padx=13, pady=8)
        props.pack(side="bottom", fill="x")
        detail = tk.Frame(props, bg="#eff8f7")
        detail.pack(fill="x")
        self.chain_button = self.action(
            detail, "整链显示", self.chain, side="right", color="white", bg=TEAL
        )
        self.chain_button.configure(disabledforeground="#71899e")
        self.detail = self.label(detail, "", 0, TEAL, True)
        self.detail.pack(side="left", fill="x", expand=True)
        self.hint = self.label(props, "", -1, INK)
        self.hint.configure(wraplength=520, justify="left", height=2)
        self.hint.pack(fill="x")
        props.bind("<Configure>", lambda e: self.hint.configure(wraplength=max(210, e.width - 35)))
        frame = tk.Frame(center, bg="white")
        frame.pack(fill="both", expand=True)
        style = ttk.Style(self)
        style.configure(
            "Trace.Treeview", rowheight=self.size + 18, font=theme.font(self.size - 1), borderwidth=0
        )
        style.configure(
            "Trace.Treeview.Heading", font=theme.font(self.size - 1, True), foreground=INK, padding=(2, 7)
        )
        style.map("Trace.Treeview", background=[("selected", ACTIVE)], foreground=[("selected", "#134877")])
        self.listing = ttk.Treeview(
            frame,
            style="Trace.Treeview",
            columns=("check", "name", "source", "value"),
            selectmode="browse",
            show="headings",
            height=1,
        )
        scroll = ttk.Scrollbar(frame, command=self.listing.yview)
        scroll.pack(side="right", fill="y")
        self.listing.configure(yscrollcommand=scroll.set)
        self.listing.pack(fill="both", expand=True)
        for key, title, w, minimum in (
            ("check", "选", 42, 38),
            ("name", "信号", 165, 132),
            ("source", "来源 / 引脚", 148, 116),
            ("value", "游标读数", 142, 101),
        ):
            align = {"check": "center", "value": "e"}.get(key, "w")
            self.listing.column(
                key, width=w, minwidth=minimum, anchor=align, stretch=key not in ("check", "value")
            )
            self.listing.heading(key, text=title, anchor=align)
        self.listing.tag_configure("odd", background="#f6f9fd")
        self.listing.tag_configure("picked", foreground=TEAL, background="#ecf8f5")
        self.listing.bind("<<TreeviewSelect>>", self.details)
        self.listing.bind("<ButtonRelease-1>", self.mark)
        self.listing.bind("<Double-Button-1>", self.double)
        self.listing.bind("<space>", self.keyboard)
        self.listing.bind("<Return>", self.keyboard)
        self.bind("<Control-Return>", lambda _: self.apply())
        self.bind("<Escape>", lambda _: self.destroy())
        self.bind("<Control-l>", lambda _: self.focus_search())
        self.box.bind("<Down>", self.first)
        self.box.bind("<Return>", self.first)
        self.message()
        self.sync_stack()
        self.render()
        self.search.trace_add("write", self.filter)
        self.grab_set()
        self.after_idle(self.focus_search)

    def label(self, parent, text, offset=0, fg=INK, bold=False):
        return tk.Label(
            parent,
            text=text,
            font=theme.font(max(11, self.size + offset), bold),
            anchor="w",
            fg=fg,
            bg=parent.cget("bg"),
        )

    def action(self, p, name, func, *, side="left", primary=False, color=INK, bg=None):
        b = tk.Button(
            p,
            text=name,
            command=func,
            font=theme.font(self.size - 1, primary),
            bd=0,
            highlightthickness=0,
            relief="flat",
            padx=14 if primary else 9,
            pady=6,
            bg=BLUE if primary else bg or p.cget("bg"),
            fg="white" if primary else color,
            cursor="hand2",
            activeforeground=BLUE,
            activebackground=ACTIVE,
        )
        b.pack(side=side, padx=2)
        return b

    def message(self, text="点选第一列或双击信号添加。空格切换，Ctrl + Enter 应用。", bad=False):
        self.msg.configure(text=text, fg=RED if bad else MUTED)

    def focus_search(self):
        self.box.focus_set()
        self.box.selection_range(0, "end")

    def first(self, _):
        if self.visible:
            self.listing.focus_set()
            self.listing.selection_set(self.visible[0])
            self.listing.focus(self.visible[0])
            self.listing.see(self.visible[0])
        return "break"

    def filter(self, *_):
        self.category = ""
        self.render()

    def group(self, category):
        self.category = category
        self.render()

    def render(self):
        matches = [s for s in self.items.values() if s.matches(self.search.get())]
        counts = Counter(s.group for s in matches)
        counts[""] = len(matches)
        for key, (row, left, num) in self.groups.items():
            active = self.category == key
            bg = ACTIVE if active else LIGHT
            row.configure(bg=bg)
            left.configure(
                bg=bg,
                fg=BLUE if active else INK if counts[key] else MUTED,
                font=theme.font(self.size, active),
            )
            num.configure(bg=bg, fg=BLUE if active else MUTED, text=str(counts[key]))
        old = self.listing.selection()
        self.listing.delete(*self.listing.get_children())
        self.visible = [s.key for s in matches if not self.category or s.group == self.category]
        for k in self.visible:
            self.listing.insert("", "end", iid=k)
            self.fill(k)
        if self.visible:
            k = old[0] if old and old[0] in self.visible else self.visible[0]
            self.listing.focus(k)
            self.listing.selection_set(k)
            self.listing.see(k)
        self.details()

    def fill(self, k):
        item = self.items[k]
        pos = self.picked.index(k) + 1 if k in self.picked else 0
        value = self.tr.reading(k)
        self.listing.item(
            k,
            values=(f"✓ {pos}" if pos else "□", item.name, item.source, value),
            tags=("picked" if pos else "odd" if self.listing.index(k) % 2 else "",),
        )

    def details(self, _=None):
        selected = self.listing.selection()
        item = self.items[selected[0]] if selected else None
        active = bool(item and item.channel)
        upgrade = active and not self.dual and item.channel != "VBUS"
        self.chain_button.configure(
            state="normal" if active else "disabled",
            text="启用双 DSP 看整链" if upgrade else "整链显示",
            bg=TEAL if active else "#dae8ed",
        )
        if not item:
            self.detail.configure(text="没有匹配的信号")
            self.hint.configure(
                text="请清除筛选或切换分类。"
                if self.dual
                else "切换到双 DSP 可查看并网、光伏、漏电采样和 IO。"
            )
            return
        unit = item.unit if item.unit != "0 / 1" else "数字量"
        self.detail.configure(text=f"{item.group}    /    {item.key}    ·    {unit}")
        self.hint.configure(text=item.tip)
        if item.key in self.picked:
            self.current = item.key
            self.sync_stack()

    def mark(self, e):
        if self.listing.identify_column(e.x) == "#1" and (k := self.listing.identify_row(e.y)):
            self.toggle(k)

    def double(self, e):
        if self.listing.identify_column(e.x) != "#1" and (k := self.listing.identify_row(e.y)):
            self.toggle(k)
        return "break"

    def keyboard(self, e):
        if e.state & 4:
            self.apply()
        elif self.listing.selection():
            self.toggle(self.listing.selection()[0])
        return "break"

    def refresh(self):
        for k in self.visible:
            self.fill(k)
        self.sync_stack()
        self.message()

    def toggle(self, k):
        if k in self.picked:
            self.remove(self.picked.index(k))
        elif len(self.picked) >= MAX_LANES:
            self.message(f"已有 {MAX_LANES} 路波形。请先移除一条，或用「整链显示」替换当前选择。", True)
        else:
            self.picked.append(k)
            self.current = k
            self.refresh()

    def sync_stack(self):
        for i, (cell, num, name, remove) in enumerate(self.selected):
            entry = self.items[self.picked[i]] if i < len(self.picked) else None
            active = entry and self.current == entry.key
            bg = ACTIVE if active else LIGHT if entry else "#f7f9fb"
            cell.configure(bg=bg)
            num.configure(bg=bg, fg=PALETTE[i] if entry else "#b7c4d3")
            remove.configure(bg=bg, text="×" if entry else "")
            name.configure(bg=bg, fg=INK if entry else MUTED, text=entry.name if entry else "空通道")
        self.count.configure(text=f"波形顺序    {len(self.picked)} / {MAX_LANES}")

    def remove(self, idx):
        if idx >= len(self.picked):
            return
        self.picked.pop(idx)
        self.current = self.picked[min(idx, len(self.picked) - 1)] if self.picked else None
        self.refresh()

    def remove_current(self):
        if self.current in self.picked:
            self.remove(self.picked.index(self.current))

    def clear(self):
        self.picked.clear()
        self.current = None
        self.refresh()

    def focus_picked(self, index):
        if index >= len(self.picked):
            return
        self.current = k = self.picked[index]
        if k not in self.visible:
            self.search.set("")
        self.listing.selection_set(k)
        self.listing.focus(k)
        self.listing.see(k)
        self.sync_stack()

    def move(self, step):
        if self.current not in self.picked:
            return
        i = self.picked.index(self.current)
        j = i + step
        if 0 <= j < len(self.picked):
            self.picked[i], self.picked[j] = self.picked[j], self.picked[i]
            self.refresh()

    def remember(self):
        if not self.picked:
            self.message("请先选择波形。", True)
            return
        title = simpledialog.askstring("保存组合", "组合名称（本次启动期间可用）", parent=self)
        self.grab_set()
        if not title or not title.strip():
            return
        name = title.strip()[:28]
        if name in self.b.saved_sets and not messagebox.askyesno(
            "组合已存在", "更新同名组合吗？", parent=self
        ):
            return
        self.b.saved_sets[name] = tuple(self.picked)
        self.b.build_pairs()
        self.message(f"组合「{name}」已加入常用组合。")

    def apply(self):
        if self.b.trial is self.tr:
            self.b.select(self.picked)
        self.destroy()

    def chain(self):
        selected = self.listing.selection()
        if selected and (code := self.items[selected[0]].channel):
            self.destroy()
            self.b.chain(code)

    def upgrade(self):
        q = self.search.get()
        self.destroy()
        self.b.enable_dsp(lambda: self.b.library(q))
