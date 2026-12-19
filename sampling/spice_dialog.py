"""Choose the sampling circuits to include in a native LTspice drawing."""
import tkinter as tk
from tkinter import ttk

from . import mcu, project, theme
from .ltspice_sampling import power_ports, unavailable_reason, usual_routes
from .model import METHODS


class SamplingExportDialog(tk.Toplevel):
    def __init__(self, parent, data, initial=None):
        super().__init__(parent, name="sampling_export")
        self.title("LTspice · 功率与采样联合仿真")
        self.transient(parent)
        self.result = None
        topology = data["topology"]
        points = project.sampling_points(topology)
        self.ports = power_ports(topology, data["power"][topology])
        self.usual = usual_routes(self.ports)
        available = tuple(dict.fromkeys((*self.usual, *(r for r in points if r in self.ports))))
        self.rows = (*available, *(r for r in points if r not in self.ports))
        width = min(940, self.winfo_screenwidth()-64)
        height = min(635, self.winfo_screenheight()-112)
        xpos = max(0, min(self.winfo_screenwidth()-width, parent.winfo_rootx()+(parent.winfo_width()-width)//2))
        ypos = max(0, min(self.winfo_screenheight()-height-60, parent.winfo_rooty()+(parent.winfo_height()-height)//2))
        self.geometry(f"{width}x{height}+{xpos}+{ypos}")
        self.minsize(min(width, 620), min(height, 360))
        shell = ttk.Frame(self, padding=16)
        shell.pack(fill="both", expand=True)
        ttk.Label(shell, text="选择采样通道", font=theme.font(20, True)).pack(anchor="w")
        ttk.Label(shell, text="点击通道勾选。功率端、模拟前端和 ADC 在同一次瞬态分析中求解。",
                  foreground=theme.MUTED).pack(anchor="w", pady=(4, 12))
        bar = ttk.Frame(shell)
        bar.pack(fill="x", pady=(0, 6))
        for title, channels in (("常用通道", self.usual), ("全选可用", available), ("清空", ())):
            ttk.Button(bar, text=title, style="SystemMini.TButton",
                       command=lambda routes=channels: self._select(routes)).pack(side="left", padx=(0, 6))
        self.count = tk.StringVar(self)
        ttk.Label(bar, textvariable=self.count, foreground=theme.MUTED).pack(side="right")
        body = ttk.Frame(shell)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.table = tree = ttk.Treeview(body, columns=("method", "source", "adc"), selectmode="browse")
        tree.grid(row=0, column=0, sticky="nsew")
        for key, title, size in (("#0","采样通道",235), ("method","电路",140),
                                 ("source","功率端口 / 工况",255), ("adc","ADC 配置",196)):
            tree.heading(key, text=title, anchor="w")
            tree.column(key, width=size, minwidth=84, stretch=True, anchor="w")
        ybar = ttk.Scrollbar(body, command=tree.yview)
        ybar.grid(row=0, column=1, sticky="ns")
        xbar = ttk.Scrollbar(body, orient="horizontal", command=tree.xview)
        xbar.grid(row=1, column=0, sticky="ew")
        tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        tree.tag_configure("off", foreground="#65778a", background="#f2f4f7")
        self.names = {r: p.name for r, p in points.items()}
        bindings = mcu.inspect_bindings(data["mcu"], points)
        for r in self.rows:
            point, record, binding = points[r], data["channels"][r], bindings[r]
            method = METHODS[point.kind][record["method"]]["title"]
            port = self.ports.get(r)
            adc = ""
            if port:
                v = record["values"]
                who = "通道设定"
                if binding["status"] == "ok":
                    v = data["mcu"]["devices"][binding["role"]]
                    who = f"{mcu.ROLES[binding['role']]} {binding['pin']}"
                adc = f"{who} · {v['adc_bits']} bit / {v['adc_ref_v']:g} V"
            source = (port.trace + (" · 并网闭合" if port.condition else "")
                      if port else unavailable_reason(r, point))
            tree.insert("", "end", iid=r, values=(method, source, adc), tags=() if port else ("off",))
        tree.bind("<ButtonRelease-1>", self._click)
        tree.bind("<space>", lambda _event: self._toggle(tree.focus()))
        foot = ttk.Frame(shell)
        foot.pack(fill="x", pady=(12, 0))
        ttk.Label(foot, text="灰色通道列出所需的物理模型。", foreground=theme.MUTED).pack(side="left")
        self.confirm = ttk.Button(foot, text="选择导出位置…", style="SystemPrimary.TButton", command=self._accept)
        self.confirm.pack(side="right")
        ttk.Button(foot, text="取消", command=self.destroy, style="System.TButton").pack(side="right", padx=7)
        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Return>", lambda _event: self._accept())
        self._select(self.usual if initial is None else (r for r in initial if r in self.ports))
        self.grab_set()
        tree.focus_set()

    def _click(self, event):
        if self.table.identify_region(event.x, event.y) in ("tree", "cell"):
            self._toggle(self.table.identify_row(event.y))

    def _toggle(self, route):
        if route in self.ports:
            self._select(self.selected ^ {route})
        return "break"

    def _select(self, routes):
        self.selected = set(routes)
        for r in self.rows:
            mark = "☑" if r in self.selected else "☐" if r in self.ports else "—"
            self.table.item(r, text=f"{mark}  {self.names[r]}")
        self.count.set(f"已选 {len(self.selected)} / {len(self.ports)} 路可用")
        self.confirm.state(["!disabled"] if self.selected else ["disabled"])

    def _accept(self):
        if self.selected:
            self.result = tuple(r for r in self.rows if r in self.selected)
            self.destroy()
