"""Selection and live measurements for the split schematic / waveform display."""

import tkinter as tk
from tkinter import ttk

from .probes import derived, domain


class PowerProbes:
    def __init__(self, views):
        self.view = views
        ed = views.editor
        self.layer = ed.circuit.probes
        self.pending = None
        self.focus = False
        self.enabled = tk.BooleanVar(ed, True)
        self.requested = set()
        self.cache = {}
        bar = ed._circuit_title.master
        ed._circuit_title.configure(text="电路图")
        for child in bar.winfo_children():
            if isinstance(child, ttk.Button) and child.cget("text") in ("适应画布", "＋", "－"):
                child.configure(width=8 if child.cget("text") == "适应画布" else 3)
        if ed.kind in ed.circuit.COUPLED:
            areas = ttk.Menubutton(bar, text="分区", width=5)
            menu = tk.Menu(areas, tearoff=False)
            areas.configure(menu=menu)
            areas.pack(side="right", padx=4)
            for name, region in [
                ("PV 侧", "pv"),
                ("电池与 DC/DC", "battery"),
                ("逆变桥与并网", "grid"),
                ("平衡桥", "balance"),
            ]:
                if region == "balance" and not ed.kind.endswith("_three"):
                    continue
                menu.add_command(label=name, command=lambda r=region: ed.circuit.focus_power_stage(r))
        self.toggle = ttk.Checkbutton(bar, text="波形探针", variable=self.enabled, command=self.switch)
        self.toggle.pack(side="left", padx=(14, 3))
        self.clear_button = ttk.Button(
            bar, text="清空", width=5, style="SystemMini.TButton", command=self.clear
        )
        self.clear_button.pack(side="left", padx=3)
        self.hint = ttk.Label(bar, style="SamplingCard.TLabel", foreground="#215880", anchor="w", width=1)
        self.hint.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.hint.bind("<Configure>", lambda e: self._fit_hint(e.width))
        self.panel = tk.Frame(ed.circuit.master, bg="#f0f5fb", width=245)
        self.panel.pack_propagate(False)

        def row(size, color, weight="normal"):
            return tk.Label(
                self.panel, bg="#f0f5fb", fg=color, font=("Microsoft YaHei UI", -size, weight), anchor="w"
            )

        self.clock = row(14, "#1c3854", "bold")
        self.clock.pack(fill="x", padx=13, pady=(10, 4))
        self.rows = [(row(13, "#375576"), row(19, "#005da8", "bold"), row(12, "#526984")) for _ in range(3)]
        self.traces = []
        ed.circuit.master.bind("<Configure>", self.layout, add="+")
        self.layer.setup(self.pick, read=self.read)
        ed.circuit.bind("<Escape>", lambda _: self.cancel())
        self.tip()

    def tip(self, msg=None):
        self.message = msg
        self._fit_hint(self.hint.winfo_width())

    def _fit_hint(self, width):
        msg = self.message or (
            "蓝圈 电压　绿菱 电流　点开关看状态　·　Shift 叠加　Ctrl 两点电压"
            if self.enabled.get()
            else "拖动平移，滚轮缩放"
        )
        if self.message is None and self.enabled.get() and width < 418:
            msg = "蓝圈电压 · 绿菱电流" if width < 260 else "点测　Shift 叠加　Ctrl 两点做差"
            if width < 125:
                msg = ""
        self.hint.configure(text=msg)

    def layout(self, e):
        c = self.view.editor.circuit
        if e.width >= 1120 and e.height >= 240:
            if not self.panel.winfo_manager():
                self.panel.pack(side="right", before=c, fill="y", padx=(6, 9), pady=(0, 8))
            self.bind_rows(e.height)
        elif self.panel.winfo_manager():
            self.panel.pack_forget()

    def bind_rows(self, height):
        v = self.view
        for i, widgets in enumerate(self.rows):
            if i >= len(self.traces) or height < 130 + 78 * i:
                for w in widgets:
                    w.pack_forget()
                continue
            tr, lo, hi = self.traces[i]
            title, value, stats = widgets
            title.configure(text=tr["label"], wraplength=215)
            value.configure(fg=v._trace_colors.get(tr["key"], "#005da8"))
            stats.configure(text=f"最小 {lo:.5g}    最大 {hi:.5g}")
            for w in widgets:
                w.pack(fill="x", padx=13, pady=(6 if w is title else 0, 0))
        self.update_values(self.position())

    def position(self):
        v = self.view
        if v._mode.get() in ("A", "B"):
            which = v._ab["AB".index(v._mode.get())]
            if which is not None:
                return which
        return v.playback.index

    def update_values(self, index):
        v = self.view
        if not self.panel.winfo_manager():
            return
        if not self.traces or not 0 <= index < len(v._coordinates):
            self.clock.configure(text="点选电路查看读数")
            return
        suffix = "µs" if v._axis_factor == 1e6 else "ms"
        self.clock.configure(text=f"探针读数    {v._mode.get()}  {v._coordinates[index]:.5g} {suffix}")
        for (trace, _, _), (_, value, _) in zip(self.traces, self.rows):
            if index >= len(trace["values"]):
                continue
            x = trace["values"][index]
            value.configure(text=trace.get("levels", {}).get(x, f"{x:.6g} {trace['unit']}"))

    def switch(self):
        self.layer.enable(self.enabled.get())
        self.tip()

    def cancel(self):
        self.layer.positive = None
        self.layer.paint()
        self.tip()

    def clear(self):
        self.pending = None
        self.focus = False
        self.view._selected = set()
        self.cancel()
        self.view._draw_wave()

    def reset(self):
        self.cache.clear()
        self.traces = []
        for widgets in self.rows:
            for w in widgets:
                w.pack_forget()
        self.clock.configure(text="正在计算…")
        self.layer.selected = set()
        self.layer.positive = None
        self.layer.hide_tip()
        self.layer.paint()

    def channel(self, key, series):
        v = self.view
        if key in series:
            return series[key]
        cache_key = (v._window_key(), key)
        if cache_key not in self.cache:
            self.cache[cache_key] = derived(key, series, v.editor.kind, v.editor._last_calc_values)
        return self.cache[cache_key]

    def extend(self):
        v = self.view
        for key in sorted(self.requested):
            tr = self.channel(key, v._series)
            if tr:
                v._series[key] = tr

    def read(self, key):
        v = self.view
        if not v.study or not v._times:
            return ""
        trace = self.channel(key, v._series)
        if trace is None:
            return "本时窗无此信号"
        i = self.position()
        if i < 0 or i >= len(trace["values"]):
            return ""
        value = trace["values"][i]
        return trace.get("levels", {}).get(value, f"{value:.5g} {trace['unit']}")

    def pick(self, key, add=False, ctrl=False):
        from .power_views import _SCOPES, _scope_key

        v = self.view
        if key == "unavailable":
            self.tip("此处没有独立波形。请点带标记的节点、电感或开关。")
            return
        if not v.study or v._shown_window is None:
            self.pending = (key, add, ctrl)
            self.tip("正在计算，完成后自动显示所选测点。")
            return
        v.editor.circuit.focus_set()
        positive = self.layer.positive
        if ctrl or positive:
            ref = domain(key, v.editor.kind, v.editor._last_calc_values)
            if not ref:
                self.tip("差分需要两个同参考的电压节点。按 Esc 退出。")
                return
            if positive is None:
                self.layer.positive = key
                self.layer.paint()
                self.tip(f"已选正端，参考 {ref}。点击负端做差，Esc 取消。")
                return
            if key == positive:
                self.cancel()
                return
            if domain(positive, v.editor.kind, v.editor._last_calc_values) != ref:
                self.tip("两点的电压参考不同，请换一个负端。Esc 取消。")
                return
            self.layer.positive = None
            self.layer.paint()
            key = f"diff:{positive}:{key}"
        tr = self.channel(key, v._series)
        if tr is None:
            self.tip("当前时窗没有这个量。请切换至「几个开关周期」复核。")
            return
        v.playback.pause()
        selected = set(v._selected or ()) if add else set()
        if key in selected:
            selected.remove(key)
        else:
            selected.add(key)
        if add and len(selected) > 6:
            self.tip("已选 6 条信号。Shift 单击取消其中一条，或单击重新选择。")
            return
        if key not in v._series:
            self.requested.add(key)
        self.focus = True
        v._selected = selected
        v._wanted_scope = None
        label = _SCOPES.get(_scope_key(key, tr))
        if label and label in v.scope_picker.cget("values"):
            v.scope_picker.set(label)
        self.tip()
        v._draw_wave()

    def finish(self):
        v = self.view
        self.traces = []
        for k, tr in v._series.items():
            if k in v._selected and k in v._frames and len(tr["values"]):
                self.traces.append((dict(tr, key=k), min(tr["values"]), max(tr["values"])))
                if len(self.traces) == 3:
                    break
        self.bind_rows(v.editor.circuit.master.winfo_height())
        keys = set()
        if self.focus:
            for key in v._selected or ():
                if key.startswith("diff:"):
                    keys.update(key.split(":")[1:])
                else:
                    keys.add(key)
        if keys != self.layer.selected or self.layer.positive is not None:
            self.layer.selected = keys
            self.layer.paint()
        if self.pending and v._shown_window:
            task, self.pending = self.pending, None
            self.pick(*task)
        elif self.focus and v._selected:
            ts = [v._series[k] for k in v._series if k in v._selected]
            if len(ts) == 1 and ts[0]["values"]:
                tr = ts[0]
                low, high = min(tr["values"]), max(tr["values"])
                label = tr["label"]
                unit = tr["unit"]
                v._notice.configure(
                    text=f"探针  {label}　 /　 窗内最小 {low:.5g}　最大 {high:.5g}　峰峰值 {high - low:.5g} {unit}　·　按当前显示采点统计"
                )
            elif ts:
                v._notice.configure(
                    text=f"已叠加 {len(ts)} 条曲线　·　单击替换，Shift 单击增减，Ctrl 单击两个同参考电压点可做差。"
                )
