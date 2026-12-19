"""Embed the frequency-domain figures at the actual size of the native Tk drawing surface."""

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure


def mount(parent):
    figure = Figure(figsize=(6.3, 4.2), dpi=94)
    chart = FigureCanvasTkAgg(figure, master=parent)
    widget = chart.get_tk_widget()
    widget.pack(fill="both", expand=True)

    def align():
        if not widget.winfo_ismapped():
            return
        width, height = widget.winfo_width(), widget.winfo_height()
        # On a high-DPI Windows display TkAgg can change the figure DPI after the first
        # resize. The Tk photo still has exactly width × height pixels.
        figure.set_dpi(94)
        figure.set_size_inches(width / figure.dpi, height / figure.dpi, forward=False)
        chart.draw_idle()

    def schedule(_event):
        widget.after_idle(align)

    widget.bind("<Map>", schedule, add="+")
    widget.bind("<Configure>", schedule, add="+")
    return figure, chart
