"""Tk/ttk styles shared by the architecture view and native workbench."""
from tkinter import ttk

BG, INK, BLUE, MUTED = "#f1f5f9", "#102238", "#1469d8", "#526987"
CARD, BOARD, LINE = "#ffffff", "#f9fbfe", "#dce5ef"
FONT = "Microsoft YaHei UI"
FLOW_COLORS = {"voltage": "#1469d8", "current": "#087f72", "temperature": "#b45228"}


def font(px=14, bold=False):
    return (FONT, -px, "bold" if bold else "normal")


def apply(root, size=14):
    style = ttk.Style(root)
    if style.theme_use() != "clam":
        style.theme_use("clam")
    root.configure(bg=BG)
    style.configure(".", font=font(size), foreground=INK)
    style.configure("TFrame", background=BG)
    style.configure("TLabel", foreground=INK, background=BG)
    style.configure("System.TFrame", background=BG)
    style.configure("SystemCard.TFrame", background=CARD)
    style.configure("System.TLabel", background=BG, foreground=INK, font=font(size))
    style.configure("System.TEntry", fieldbackground=CARD, bordercolor="#d8e3ef", padding=7)
    style.configure("System.TCombobox", fieldbackground=CARD, bordercolor="#d8e3ef", padding=7)
    style.configure("SystemConclusion.TLabel", background="#e8f1fc", foreground="#173e6b",
                    font=font(size, True), padding=(8,6), anchor="w")
    for name, padding in (("System.TButton",(12,7)), ("SystemToolbar.TButton",(12,8)), ("SystemMini.TButton",(8,4))):
        style.configure(name, background=CARD, foreground=INK, bordercolor="#cedbea",
                        lightcolor=CARD, darkcolor=CARD, relief="flat", padding=padding, font=font(max(size-1, 11)))
        style.map(name, background=[("active","#e7f0ff")],
                  bordercolor=[("focus",BLUE),("active","#9bbdeb")])
    style.configure("SystemPrimary.TButton", background=BLUE, foreground=CARD, padding=(12,8),
                    bordercolor=BLUE, lightcolor=BLUE, darkcolor=BLUE, font=font(size-1, True))
    style.map("SystemPrimary.TButton", background=[("disabled","#e6eef8"),("active","#0c53b5")],
              foreground=[("disabled",MUTED)],bordercolor=[("disabled","#e6eef8"),("focus","#82b7fc")])
    for key, color, bg in (("fail","#a32a29","#fff0ed"), ("warn","#924d10","#fff4e1"),
                           ("missing","#425c78","#edf3f9"), ("first","#245590","#edf5ff")):
        name = "Review" + key + ".TButton"
        style.configure(name, background=bg, foreground=color, bordercolor=bg, lightcolor=bg, darkcolor=bg,
                        padding=(8,4), font=font(13,True))
        style.map(name, bordercolor=[("active",color)], background=[("active",bg)])
    style.configure("Workbench.TFrame",background=INK)
    style.configure("WorkbenchTitle.TLabel",background=INK, foreground=CARD, font=font(size+5, True))
    style.configure("WorkbenchMeta.TLabel",background=INK, foreground="#b5cbe1",font=font(size-1))
    style.configure("Workbench.TButton",background="#203952",foreground=CARD,bordercolor="#35536f",
                    lightcolor="#203952",darkcolor="#203952",padding=(10,6),font=font(size-1, True))
    style.map("Workbench.TButton",background=[("active","#2d4d6d")])
    style.configure("WorkbenchPrimary.TMenubutton",background=BLUE,foreground=CARD,bordercolor=BLUE,
                    lightcolor=BLUE,darkcolor=BLUE,padding=(11,6),font=font(size-1, True))
    style.map("WorkbenchPrimary.TMenubutton",background=[("active","#0e58b7")])
    style.configure("TNotebook",background=BG,borderwidth=0)
    style.configure("TNotebook.Tab",background="#dde4ec",foreground=INK,padding=(12,7),font=font(size-1, True))
    style.map("TNotebook.Tab",background=[("selected",CARD),("active","#e8f1fc")],foreground=[("selected",BLUE)])
    style.configure("Treeview",background=CARD,fieldbackground=CARD,rowheight=max(27,size+13),font=font(size-1))
    style.configure("Treeview.Heading",background="#e9f1f9",foreground=INK,font=font(size-1,True))
    style.map("Treeview",background=[("selected","#d7e9ff")],foreground=[("selected",INK)])
    return style
