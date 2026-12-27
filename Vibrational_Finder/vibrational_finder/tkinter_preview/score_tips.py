"""One delayed tooltip per result table, resolved by current row and column."""
import tkinter as tk
from tkinter import ttk

from vibrational_finder.interface_model.result_help import score_tip


class ScoreTips:
    def __init__(self, tree, rows):
        self.tree, self.rows = tree, rows
        self.cell = self.timer = self.popup = None
        tree.bind("<Motion>", self.motion, add="+")
        for event in ("<Leave>", "<ButtonPress>", "<MouseWheel>", "<KeyPress>", "<Unmap>", "<Destroy>"):
            tree.bind(event, self.hide, add="+")

    def hide(self, event=None):
        if self.timer:
            self.tree.after_cancel(self.timer)
        if self.popup:
            self.popup.destroy()
        self.timer = self.popup = self.cell = None

    def motion(self, event):
        tree = self.tree
        key = tree.identify_row(event.y)
        column = tree.identify_column(event.x)
        row = self.rows.get(key)
        if not row or not column or column == "#0":
            self.hide()
            return
        if self.cell == (key, column):
            return
        self.hide()
        self.cell = key, column
        self.timer = tree.after(400, self.show, key, column, row)

    def show(self, key, column, row):
        self.timer = None
        tree = self.tree
        x, y = tree.winfo_pointerxy()
        if (self.rows.get(key) is not row or tree.identify_row(y-tree.winfo_rooty()) != key
                or tree.identify_column(x-tree.winfo_rootx()) != column):
            self.hide()
            return
        index = tuple(tree["columns"]).index(tree.column(column, "id"))
        text = score_tip(row, index + (len(row.cells) == 3))
        if not text:
            return
        tip = self.popup = tk.Toplevel(tree)
        tip.withdraw()
        tip.overrideredirect(True)
        ttk.Label(tip, text=text, wraplength=420, padding=10, relief="solid", borderwidth=1).pack()
        tip.update_idletasks()
        x = min(x+10, tree.winfo_screenwidth()-tip.winfo_reqwidth()-6)
        height = tip.winfo_reqheight()
        y = y+20 if y+height+20 < tree.winfo_screenheight() else y-height-10
        tip.geometry(f"+{max(0, x)}+{max(0, y)}")
        tip.deiconify()
