"""Render the bundled sampling methods book in a native application pane."""
from pathlib import Path
import re
import tkinter as tk
from tkinter import ttk
from urllib.parse import urlsplit
import webbrowser

from . import theme


MANUAL_TITLE = "采样计算方法与公式说明"
MANUAL_PATH = Path(__file__).resolve().with_name("assets") / "sampling_methods.html"
METHOD_ANCHORS = {
    ("voltage", "divider"): "divider",
    ("voltage", "differential"): "differential",
    ("voltage", "isolated"): "isolated",
    ("voltage", "dc_component"): "dc-component",
    ("voltage", "insulation"): "insulation",
    ("voltage", "pe"): "pe",
    ("current", "differential"): "shunt-differential",
    ("current", "shunt"): "shunt-noninverting",
    ("current", "hall"): "hall",
    ("current", "residual"): "residual",
    ("current", "dc_component"): "dc-component",
    ("temperature", "ntc"): "ntc",
    ("temperature", "pt100"): "pt100",
    ("temperature", "linear"): "linear-temperature",
}


class ManualPane(ttk.Frame):
    def __init__(self, parent, *, on_return=None, on_current=None, path=MANUAL_PATH, title=MANUAL_TITLE,
                 on_navigate=None):
        super().__init__(parent, style="SystemCard.TFrame")
        self.reader = None
        self.anchor = "top"
        self._pending_scroll = None
        self._needs_scroll = False
        self.file_url = path.as_uri()
        self.on_navigate = on_navigate
        toolbar = ttk.Frame(self, padding=(10, 8))
        toolbar.pack(fill="x")
        if on_return:
            ttk.Button(toolbar, text="← 返回通道公式", command=on_return,
                       style="SystemMini.TButton").pack(side="left", padx=(0, 8))
        else:
            ttk.Label(toolbar, text=title, font=theme.font(15, True)).pack(side="left", padx=(0, 8))
        ttk.Button(toolbar, text="目录", command=lambda: (on_navigate or self.goto)("contents"),
                   style="SystemMini.TButton").pack(side="left")
        if on_current:
            ttk.Button(toolbar, text="当前电路", command=on_current,
                       style="SystemMini.TButton").pack(side="left", padx=5)
        ttk.Button(toolbar, text="浏览器打开", command=self.open_in_browser,
                   style="SystemMini.TButton").pack(side="right")
        ttk.Separator(self).pack(fill="x")

        try:
            source = path.read_text(encoding="utf-8")
            # The embedded HTML reader cannot handle interactive inline SVG.
            # Keep the chapter captions and route these links to the native viewer.
            if path.name == "architecture.html" and on_navigate:
                source = re.sub(r'<!-- map:(flow|tree) -->.*?<!-- /map -->',
                                lambda m: '<p class="note"><a href="#show-' + m[1] + '">打开交互式' +
                                ("设计流程图" if m[1] == "flow" else "软件功能树") + ' →</a></p>', source, flags=re.S)
            from tkinterweb import HtmlFrame

            reader = HtmlFrame(self, horizontal_scrollbar="auto", messages_enabled=False,
                               threading_enabled=False, javascript_enabled=False,
                               forms_enabled=False, objects_enabled=False, on_link_click=self._follow_link)
            try:
                reader.load_html(source, base_url=self.file_url)
            except (OSError, tk.TclError):
                reader.destroy()
                raise
            reader.pack(fill="both", expand=True)
            self.reader = reader
            reader.html.bind("<Map>", self._queue_scroll, add="+")
            reader.html.bind("<Configure>", self._queue_scroll, add="+")
        except (ImportError, OSError, tk.TclError):
            ttk.Label(self, text="无法载入内置阅读器。可以用上方按钮打开本地 HTML 手册。",
                      padding=16, wraplength=420).pack(anchor="nw")

    def goto(self, anchor):
        self.anchor = anchor
        self._needs_scroll = True
        self._queue_scroll()

    def _queue_scroll(self, _event=None):
        if self.reader is not None and self._needs_scroll and self._pending_scroll is None:
            self._pending_scroll = self.after_idle(self._scroll)

    def _scroll(self):
        self._pending_scroll = None
        # The first notebook-to-HTML swap may run the idle callback before
        # Tk has assigned the HTML viewport a size.
        viewport = self.reader.html
        if not viewport.winfo_ismapped() or viewport.winfo_height() <= 1:
            return
        self._needs_scroll = False
        try:
            target = self.reader.document.getElementById(self.anchor)
            self.reader.yview(target.node)
        except tk.TclError:
            self.reader.yview_moveto(0)

    def open_in_browser(self):
        webbrowser.open(f"{self.file_url}#{self.anchor}")

    def destroy(self):
        if self._pending_scroll is not None:
            self.after_cancel(self._pending_scroll)
        super().destroy()

    def _follow_link(self, url):
        target = urlsplit(url)
        if target.scheme == "https":
            webbrowser.open(url)
        elif target.fragment and re.fullmatch(r"[a-z0-9-]+", target.fragment):
            (self.on_navigate or self.goto)(target.fragment)


class GuideWindow(tk.Toplevel):
    """Browse the same two offline HTML books inside the app or in a browser."""
    TITLES = {"tutorial": "使用教程", "architecture": "软件功能架构"}

    def __init__(self, app, key):
        super().__init__(app.root)
        self.app = app
        self.title("工作台帮助")
        self.geometry(f"{min(1190, self.winfo_screenwidth()-65)}x{min(840, self.winfo_screenheight()-100)}")
        self.minsize(820,520)
        self.key = self.pane = None
        self.buttons = {}
        sidebar = ttk.Frame(self, padding=12, style="System.TFrame")
        sidebar.pack(side="left",fill="y")
        for name,title in self.TITLES.items():
            button = ttk.Button(sidebar, text=title, command=lambda k=name:self.show(k))
            button.pack(fill="x", pady=(0,5))
            self.buttons[name]=button
        ttk.Button(sidebar,text="流程图与功能树  F3",command=app.show_map,
                   style="System.TButton").pack(fill="x",pady=(0,5))
        self.bind("<F3>", lambda _e:app.show_map())
        ttk.Label(sidebar,text="按关键词查找章节",font=theme.font(13),foreground=theme.MUTED).pack(anchor="w",pady=(14,4))
        self.filter = tk.StringVar(self)
        field = ttk.Entry(sidebar,textvariable=self.filter,font=theme.font(14),style="System.TEntry",width=20)
        field.pack(fill="x",pady=(0,6))
        self.contents = ttk.Treeview(sidebar, show="tree", selectmode="browse",height=7)
        self.contents.column("#0",width=210)
        self.contents.pack(fill="both",expand=True)
        self.filter.trace_add("write",self._filter)
        self.contents.bind("<<TreeviewSelect>>",self._select)
        field.bind("<Return>",lambda _e:self._first())
        field.bind("<Escape>",lambda _e:self.filter.set(""))
        self.bind("<Control-f>",lambda _e:field.focus_set())
        ttk.Button(sidebar,text="打开 6 kW 额定示例副本",style="System.TButton",
                   command=self._example).pack(fill="x",pady=(9,0))
        self.show(key)

    def _example(self):
        if self.app.load_example(0):
            self.app.root.lift()

    def show(self,key):
        if self.key == key:
            return
        if self.pane is not None:
            self.pane.destroy()
        path = MANUAL_PATH.parent / "help" / (key+".html")
        text = path.read_text(encoding="utf-8")
        sections = list(re.finditer(r'<h2 id="([a-z-]+)">([^<]+)</h2>',text))
        self.chapters = {"top":("封面与目录","目录")}
        for i,section in enumerate(sections):
            end = sections[i+1].start() if i+1<len(sections) else len(text)
            self.chapters[section[1]] = section[2],re.sub("<[^>]+>"," ",text[section.start():end]).casefold()
        self.key = key
        self.title(self.TITLES[key]+" · 工作台帮助")
        for name,button in self.buttons.items():
            button.configure(style="SystemPrimary.TButton" if key==name else "System.TButton")
        self.pane = ManualPane(self,path=path,title=self.TITLES[key],on_navigate=self.go)
        self.pane.pack(fill="both",expand=True)
        self.filter.set("")
        self.go("top")

    def _filter(self,*_):
        self.contents.delete(*self.contents.get_children())
        terms = self.filter.get().casefold().split()
        for key,(heading,body) in self.chapters.items():
            if all(word in body for word in terms):
                self.contents.insert("","end",iid=key,text=heading)
        if not self.contents.get_children():
            self.contents.insert("", "end", iid="empty", text="无匹配章节")

    def _first(self):
        items=self.contents.get_children()
        if items and items[0] in self.chapters:
            self.go(items[0])

    def _select(self,_event):
        rows=self.contents.selection()
        if rows and rows[0] in self.chapters and rows[0]!=self.pane.anchor:
            self.pane.goto(rows[0])

    def go(self,anchor):
        if anchor in ("show-flow","show-tree"):
            self.app.show_map(anchor[5:])
            return
        if anchor == "contents":
            self.contents.selection_remove(*self.contents.selection())
        elif anchor in self.chapters:
            if not self.contents.exists(anchor):
                self.filter.set("")
            self.contents.selection_set(anchor)
            self.contents.see(anchor)
        self.pane.goto(anchor)
