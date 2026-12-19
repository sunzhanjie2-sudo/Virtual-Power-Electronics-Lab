"""Interactive diagram reader for the real workbench, with no browser dependency."""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import architecture_map as chart
from . import project, theme


class _Drawing:
    def __init__(self, window):
        self.canvas = window.canvas
        self.z, self.dx, self.dy = window.scale, window.dx, window.dy

    def begin(self, key):
        pass

    def end(self):
        pass

    def coords(self, points):
        return [n for x, y in points for n in (self.dx + x * self.z, self.dy + y * self.z)]

    def line(self, points, color, width, dash=False):
        self.canvas.create_line(
            *self.coords(points),
            fill=color,
            width=max(1, width * self.z),
            dash=(7, 5) if dash else (),
            joinstyle="round",
        )

    def rect(self, x, y, w, h, fill, stroke="none", width=0, r=0):
        x2, y2 = x + w, y + h
        style = dict(fill=fill, outline="" if stroke == "none" else stroke, width=width * self.z)
        if r:
            corners = (
                (x + r, y),
                (x2 - r, y),
                (x2, y),
                (x2, y + r),
                (x2, y2 - r),
                (x2, y2),
                (x2 - r, y2),
                (x + r, y2),
                (x, y2),
                (x, y2 - r),
                (x, y + r),
                (x, y),
            )
            self.canvas.create_polygon(*self.coords(corners), smooth=True, **style)
        else:
            self.canvas.create_rectangle(*self.coords(((x, y), (x2, y2))), **style)

    def poly(self, points, fill, stroke="none", width=0):
        self.canvas.create_polygon(
            *self.coords(points),
            fill=fill,
            outline="" if stroke == "none" else stroke,
            width=width * self.z,
        )

    def text(self, x, y, value, size, color, bold=False, align="middle"):
        self.canvas.create_text(
            self.dx + x * self.z,
            self.dy + y * self.z,
            text=value,
            fill=color,
            anchor={"start": "w", "middle": "center", "end": "e"}[align],
            font=theme.font(max(8, round(size * self.z)), bold),
        )


class ArchitectureWindow(tk.Toplevel):
    def __init__(self, app, view="flow"):
        super().__init__(app.root)
        self.app = app
        self.title("软件架构图 · " + chart.APP)
        self.geometry(
            f"{min(1420, self.winfo_screenwidth() - 46)}x{min(950, self.winfo_screenheight() - 92)}"
        )
        self.minsize(940, 590)
        self.configure(bg=chart.PAPER)
        self.top = None
        self.selected = self.hover = ""
        self.routes = {}
        self.dx = self.dy = 0
        self.scale = 1
        self.drag = None
        self.buttons = {}
        bar = tk.Frame(self, bg=chart.INK, padx=16, pady=10)
        bar.pack(fill="x")
        for key, title in chart.VIEWS.items():
            b = tk.Button(
                bar,
                text=title,
                command=lambda k=key: self.show(k),
                font=theme.font(15, True),
                relief="flat",
                bd=0,
                padx=15,
                pady=6,
                activebackground="#e9f5ff",
                activeforeground=chart.NAVY,
                cursor="hand2",
            )
            b.pack(side="left", padx=(0, 4))
            self.buttons[key] = b
        self.context = tk.Label(bar, bg=chart.INK, fg="#d7e8f7", font=theme.font(14), anchor="w")
        self.context.pack(side="left", padx=14)
        for title, action in (
            ("导出 SVG", self.export),
            ("适应窗口", self.fit),
            ("＋", lambda: self.zoom(1.2)),
            ("－", lambda: self.zoom(1 / 1.2)),
        ):
            tk.Button(
                bar,
                text=title,
                command=action,
                bg=chart.NAVY,
                fg="white",
                font=theme.font(14),
                bd=0,
                padx=11,
                pady=5,
                activebackground=chart.BLUE,
                activeforeground="white",
                cursor="hand2",
            ).pack(side="right", padx=3)
        self.percent = tk.Label(bar, bg=chart.INK, fg="#dae6f3", font=theme.font(13), width=6)
        self.percent.pack(side="right")
        footer = tk.Frame(self, bg="white", padx=20, pady=10)
        footer.pack(side="bottom", fill="x")
        tk.Frame(self, bg="#cbd8e3", height=1).pack(side="bottom", fill="x")
        self.launch = ttk.Button(
            footer, text="打开功能", command=self.activate, style="SystemPrimary.TButton"
        )
        self.launch.pack(side="right", padx=(10, 0))
        self.read = ttk.Button(footer, text="阅读章节", command=self.chapter, style="System.TButton")
        self.read.pack(side="right", padx=(12, 0))
        body = tk.Frame(footer, bg="white")
        body.pack(side="left", fill="x", expand=True)
        row = tk.Frame(body, bg="white", height=32)
        row.pack(fill="x")
        row.pack_propagate(False)
        self.title_label = tk.Label(row, bg="white", fg=chart.INK, font=theme.font(16, True))
        self.title_label.pack(side="left")
        self.choice = ttk.Combobox(
            row, state="readonly", style="System.TCombobox", font=theme.font(13), width=44
        )
        self.detail = tk.Label(
            body,
            bg="white",
            fg=chart.SUB,
            justify="left",
            font=theme.font(14),
            anchor="nw",
            height=2,
            width=1,
        )
        self.detail.pack(fill="x", pady=(3, 0))
        body.bind("<Configure>", lambda e: self.detail.configure(wraplength=max(280, e.width - 8)))
        self.canvas = tk.Canvas(self, bg=chart.PAPER, highlightthickness=0, takefocus=True)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self.fit())
        self.canvas.bind("<Button-1>", self._press)
        self.canvas.bind("<Double-Button-1>", self._double)
        self.canvas.bind("<ButtonRelease-1>", lambda _e: setattr(self, "drag", None))
        self.canvas.bind("<B1-Motion>", self._pan)
        self.canvas.bind("<Motion>", self._motion)
        self.canvas.bind("<Leave>", lambda _e: self._highlight(""))
        self.canvas.bind("<MouseWheel>", lambda e: self.zoom(1.13 if e.delta > 0 else 1 / 1.13, e.x, e.y))
        self.canvas.bind("<Home>", lambda _e: self.fit())
        for key, step in (("Right", 1), ("Down", 1), ("Left", -1), ("Up", -1)):
            self.canvas.bind("<" + key + ">", lambda _e, s=step: self._step(s))
        self.canvas.bind("<Return>", lambda _e: self.activate())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Control-Tab>", lambda _e: self.show("tree" if self.view == "flow" else "flow"))
        self.bind("<FocusIn>", lambda _e: self.refresh())
        self.show(view)

    def show(self, view):
        self.view = view
        self.boxes = {b.key: b for b in chart.layout(view)[0]}
        for key, button in self.buttons.items():
            button.configure(
                bg="white" if key == view else chart.INK, fg=chart.INK if key == view else "#cce1f5"
            )
        self.hover = ""
        self.refresh()
        self.select(self.selected if self.selected in self.boxes else "")
        self.fit()
        self.canvas.focus_set()

    def refresh(self):
        top = self.app.data["topology"]
        if self.top != top:
            self.top = top
            self.context.configure(text=project.TOPS[top][0])
            self.disabled = {key: msg for key in chart.TOPICS if (msg := chart.unavailable(top, key))}
            self.select(self.selected if self.selected in self.boxes else "")

    def fit(self):
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if min(w, h) < 10:
            return
        self.scale = min(w / chart.WIDTH, h / chart.HEIGHT)
        self.dx, self.dy = (w - chart.WIDTH * self.scale) / 2, (h - chart.HEIGHT * self.scale) / 2
        self.draw()

    def zoom(self, factor, x=None, y=None):
        z = max(0.58, min(3.5, self.scale * factor))
        if x is None:
            x, y = self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2
        self.dx, self.dy = x + (self.dx - x) * z / self.scale, y + (self.dy - y) * z / self.scale
        self.scale = z
        self.draw()

    def draw(self):
        if self.canvas.winfo_width() < 10:
            return
        self.canvas.delete("all")
        chart.paint(
            _Drawing(self), self.view, selected=self.selected, hover=self.hover, disabled=self.disabled
        )
        self.percent.configure(text=f"{self.scale:.0%}")

    def hit(self, e):
        x, y = (e.x - self.dx) / self.scale, (e.y - self.dy) / self.scale
        return next((key for key, box in self.boxes.items() if box.contains(x, y)), "")

    def _highlight(self, key):
        if key != self.hover:
            self.hover = key
            self.canvas.configure(cursor="hand2" if key else "")
            self.draw()

    def _motion(self, e):
        self._highlight(self.hit(e))

    def _press(self, e):
        self.canvas.focus_set()
        key = self.hit(e)
        self.drag = None if key else (e.x, e.y)
        self.select(key)

    def _double(self, e):
        key = self.hit(e)
        if key and key == self.selected:
            self.activate()
        else:
            self._press(e)

    def _pan(self, e):
        if self.drag is not None:
            x, y = self.drag
            self.dx += e.x - x
            self.dy += e.y - y
            self.canvas.move("all", e.x - x, e.y - y)
            self.drag = (e.x, e.y)

    def _step(self, step):
        keys = list(self.boxes)
        i = keys.index(self.selected) if self.selected else (-1 if step > 0 else 0)
        self.select(keys[(i + step) % len(keys)])
        box = self.boxes[self.selected]
        for axis, extent, center, size in (
            ("dx", self.canvas.winfo_width(), box.x, box.w),
            ("dy", self.canvas.winfo_height(), box.y, box.h),
        ):
            pos = getattr(self, axis) + center * self.scale
            if min(pos, extent - pos) < size * self.scale / 2:
                setattr(self, axis, extent / 2 - center * self.scale)
        self.draw()

    def select(self, key):
        previous = self.app.kind
        if self.selected == key and self.routes and self.choice.current() >= 0:
            previous = list(self.routes)[self.choice.current()]
        self.selected = key
        topic = chart.TOPICS.get(key)
        reason = self.disabled.get(key, "")
        self.choice.pack_forget()
        self.routes = {}
        if key in chart.CHANNELS and not reason:
            self.routes = chart.channels(self.top, key)
            self.choice.configure(values=list(self.routes.values()))
            self.choice.current(list(self.routes).index(previous) if previous in self.routes else 0)
            self.choice.pack(side="left", padx=16)
        self.title_label.configure(
            text=(self.boxes[key].title if topic else "图上导航") + ("　·　" + reason if reason else ""),
            fg=chart.RETURN if reason else chart.INK,
        )
        self.detail.configure(
            text=topic.detail
            if topic
            else "单击节点查看用途，双击进入功能。滚轮缩放，拖动空白处平移。方向键选择节点，回车打开，Ctrl+Tab 切换视图。"
        )
        action = {
            "project": "回到系统画布",
            "home": "回到系统画布",
            "output": "查看导出步骤",
            "tools": "查看控制章节",
            "gate": "查看联检",
            "revise": "定位联检",
            "check": "查看联检",
            "spice": "前往主功率",
            "bus": "前往主功率",
        }
        self.launch.configure(
            text="当前不可用" if reason else "打开测点" if self.routes else action.get(key, "打开功能")
        )
        self.launch.state(["disabled" if reason or not key else "!disabled"])
        self.draw()

    def chapter(self):
        self.app.architecture_book().go(chart.TOPICS[self.selected or "home"].chapter)

    def activate(self):
        key = self.selected
        app = self.app
        if self.top != app.data["topology"]:
            self.refresh()
            return
        if not key or key in self.disabled:
            return
        if key in ("tools", "output", "history", "tutorial"):
            if key == "tools":
                self.chapter()
            elif key == "output":
                app.tutorial().go("output")
            elif key == "history":
                app.open_release_history()
            else:
                app.tutorial()
            return
        if not app._ready():
            self.detail.configure(
                text="当前页面有未确认的参数或无效输入。请先在原页面采用、撤销或修正，再打开功能。"
            )
            return
        route = list(self.routes)[self.choice.current()] if self.routes else None
        self.destroy()
        app.root.lift()
        app.root.focus_set()
        if route:
            app.open_channel(route)
        elif key in ("power", "wave", "pv", "battery", "grid", "bus", "spice"):
            stage = {"bus": "balance"}.get(key, key if key in ("pv", "battery", "grid") else None)
            app.open_power(stage)
            app.editor.tabs.select(
                app.editor._power_views.loss_page if key == "wave" else app.editor._circuit_page
            )
            if key == "spice":
                app.editor.spice_button.focus_set()
                app.status.set("在「导出 LTspice」中选择纯功率仿真或功率＋采样电路联合仿真。")
        elif key in ("main", "aux", "mcu"):
            app.open_mcu(None if key == "mcu" else key)
        elif key in ("gate", "revise", "review", "check"):
            app.open_review()
        else:
            if key == "manual":
                app.back_to_architecture()
            actions = {
                "home": app.back_to_architecture,
                "project": app.back_to_architecture,
                "mag": app.open_magnetics,
                "fra": app.open_fra,
                "sil": app.open_c_sil,
                "joint": app.open_joint,
                "digital": app.open_digital,
                "trip": app.open_current_chain,
                "scan": app.open_scan,
                "find": app.finder,
                "manual": app.help,
            }
            actions[key]()

    def export(self):
        path = filedialog.asksaveasfilename(
            parent=self,
            title="导出完整软件架构图",
            initialfile=chart.VIEWS[self.view] + ".svg",
            filetypes=[("SVG 矢量图", "*.svg")],
            defaultextension=".svg",
        )
        if path:
            try:
                Path(path).write_text(chart.svg(self.view), encoding="utf-8")
            except OSError as exc:
                messagebox.showerror("导出失败", str(exc), parent=self)
            else:
                self.detail.configure(text="已导出完整功能图，包含各拓扑的入口。文件位于 " + path)
