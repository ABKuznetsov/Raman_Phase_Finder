"""One dialog for both Raman frontends. It runs outside the host event loop."""

import csv
import json
from pathlib import Path
import tarfile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from zipfile import BadZipFile

from .inputs import load_variants
from .mode_display import annotations, mode_name
from .project_data import restore, snapshot
from .spectrum import simulate


class Window:
    def __init__(self, root, destination, can_publish, saved=()):
        self.root = root
        self.destination = destination
        self.can_publish = can_publish
        self.dataset = self.result = None
        self.root.title("Raman — спектры из готовых данных")
        self.root.geometry("960x660")
        self.root.minsize(680, 490)
        frame = ttk.Frame(root, padding=10)
        frame.pack(fill="both", expand=True)
        tools = ttk.Frame(frame)
        tools.pack(fill="x")
        ttk.Button(tools, text="Открыть данные…", command=self.open).pack(side="left")
        self.name = tk.StringVar(value="Выберите карточку .rref, JSON тензоров или архив расчёта")
        ttk.Label(tools, textvariable=self.name).pack(side="left", padx=10)
        self.tables = ttk.Combobox(tools, state="readonly", width=26)
        self.tables.bind("<<ComboboxSelected>>", lambda _: self.display(self.datasets[self.tables.current()]))
        if saved:
            choices = [f"{item['dataset']['name']} · {item['dataset']['digest'][:8]}" for item in saved]
            picker = ttk.Combobox(tools, values=choices, state="readonly", width=23)
            picker.set("Из проекта…")
            picker.pack(side="right")
            picker.bind("<<ComboboxSelected>>", lambda event: self.open_saved(saved[picker.current()]))

        controls = ttk.Frame(frame, padding=(0, 8))
        controls.pack(fill="x")
        self.values = {}
        self.projection_fields = []
        choices = (("material", "Образец", "Порошок", ("Порошок", "Монокристалл")),
                   ("geometry", "Геометрия Порту", "Z(XX)-Z", ("Z(XX)-Z", "Z(XY)-Z", "Z(X*)-Z", "X(YZ)-X", "Z(XY)Z", "Z(XY)X")),
                   ("profile", "Профиль", "Gaussian", ("Gaussian", "Lorentzian")))
        for i, (key, label, default, items) in enumerate(choices):
            var = self.values[key] = tk.StringVar(value=default)
            ttk.Label(controls, text=label).grid(row=0, column=i*2, sticky="w", padx=(0, 6))
            field = ttk.Combobox(controls, width=14, values=items, textvariable=var,
                                 state="normal" if key == "geometry" else "readonly")
            field.grid(row=0, column=i*2+1, sticky="w", padx=(0, 14), pady=3)
            self.projection_fields.append((field, "normal" if key == "geometry" else "readonly"))
        numbers = (("laser", "Лазер, нм", "532"), ("temperature", "Температура, K", "300"),
                   ("width", "Ширина полосы, см⁻¹", "8"), ("resolution", "Прибор, FWHM см⁻¹", "0"),
                   ("step", "Шаг, см⁻¹", "0.25"), ("rx", "Поворот X, °", "0"), ("ry", "Поворот Y, °", "0"),
                   ("rz", "Поворот Z, °", "0"))
        for i, (key, label, default) in enumerate(numbers):
            var = self.values[key] = tk.StringVar(value=default)
            row, column = divmod(i, 3)
            ttk.Label(controls, text=label).grid(row=row+1, column=column*2, sticky="w", padx=(0, 6))
            field = ttk.Entry(controls, width=14, textvariable=var)
            field.grid(row=row+1, column=column*2+1, sticky="w", padx=(0, 14), pady=3)
            self.projection_fields.append((field, "normal"))
        self.info = tk.StringVar()
        ttk.Label(frame, textvariable=self.info, wraplength=850).pack(fill="x")
        self.canvas = tk.Canvas(frame, background="white", highlightthickness=1, highlightbackground="#aeb8c4")
        self.canvas.pack(fill="both", expand=True, pady=8)
        self.canvas.bind("<Configure>", lambda event: self.plot())
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        self.build_button = ttk.Button(bar, text="Построить", command=self.build)
        self.build_button.pack(side="left")
        self.export_button = ttk.Button(bar, text="CSV…", command=self.export)
        self.export_button.pack(side="left", padx=6)
        self.publish_button = ttk.Button(bar, text="Сохранить в проект", command=self.publish)
        if can_publish:
            self.publish_button.pack(side="right")
        self.buttons()
        for var in self.values.values():
            var.trace_add("write", self.invalidate)

    def buttons(self):
        optical = self.dataset is not None and any(m.tensors for m in self.dataset.modes)
        for field, enabled_state in self.projection_fields:
            field.configure(state=enabled_state if optical else "disabled")
        self.build_button.configure(state="normal" if optical else "disabled")
        self.export_button.configure(state="normal" if self.result is not None else "disabled")
        self.publish_button.configure(state="normal" if self.result is not None else "disabled")

    def invalidate(self, *_):
        if self.result is not None and self.result["kind"] == "spectrum":
            self.result = None
            self.info.set("Параметры изменены. Нажмите «Построить».")
            self.buttons()
            self.plot()

    def open(self):
        selected = filedialog.askopenfilename(parent=self.root, filetypes=[
            ("Расчёты Raman", "*.rref *.vsref *.json *.gz *.tgz *.tar *.zip *.bands *.dat"), ("Все файлы", "*")])
        if not selected:
            return
        try:
            datasets = load_variants(selected, estimate_bonds=True)
        except (OSError, ValueError, KeyError, TypeError, IndexError, BadZipFile, tarfile.TarError) as exc:
            messagebox.showerror("Raman", str(exc), parent=self.root)
            return
        self.datasets = datasets
        self.tables.pack_forget()
        if len(datasets) > 1:
            self.tables.configure(values=[d.member.split("/")[-2] for d in datasets])
            self.tables.current(0)
            self.tables.pack(side="left")
        self.display(datasets[0])

    def open_saved(self, entry):
        try:
            dataset, params = restore(entry)
        except (ValueError, KeyError, TypeError) as exc:
            messagebox.showerror("Raman", str(exc), parent=self.root)
            return
        self.result = None
        fields = {"geometry":"geometry", "profile":"profile", "laser":"laser_nm", "temperature":"temperature_K",
                  "width":"linewidth_cm1", "resolution":"instrument_fwhm_cm1", "step":"sampling_cm1",
                  "rx":"orientation_x_deg", "ry":"orientation_y_deg", "rz":"orientation_z_deg"}
        for control, key in fields.items():
            if key in params:
                self.values[control].set(str(params[key]))
        if "sample_form" in params:
            self.values["material"].set("Порошок" if params["sample_form"] == "powder" else "Монокристалл")
        self.tables.pack_forget()
        self.display(dataset)

    def display(self, dataset):
        self.dataset = dataset
        self.name.set(self.dataset.name)
        self.result = None
        count = sum(bool(m.tensors) for m in self.dataset.modes)
        if count:
            self.build()
        else:
            self.result = dict(kind="bands", title=self.dataset.name + " · фононы Γ", x=[], y=[],
                               bands=[(m.frequency, mode_name(m), None) for m in self.dataset.modes],
                               parameters={"source_sha256": self.dataset.digest, "source": self.dataset.source,
                                           "archive_member": self.dataset.member, "data_kind": "phonon_positions"})
            self.info.set(f"{self.dataset.note} Позиций мод: {len(self.dataset.modes)}. Raman-тензоров в наборе нет.")
        self.buttons()
        self.plot()

    def build(self):
        def number(key):
            return float(self.values[key].get().replace(",", "."))
        f = self.values
        try:
            x, y, areas, settings = simulate(self.dataset, f["geometry"].get(),
                "powder" if f["material"].get() == "Порошок" else "crystal",
                tuple(number(key) for key in ("rx", "ry", "rz")), number("laser"), number("temperature"),
                number("width"), number("resolution"), f["profile"].get(), number("step"))
        except (ValueError, OverflowError) as exc:
            self.info.set(str(exc))
            self.result = None
        else:
            title = f"{self.dataset.name} · {f['material'].get()} · {settings['geometry']}"
            self.result = dict(kind="spectrum", title=title[:200], x=x, y=y,
                               bands=[(m.frequency, mode_name(m), area) for m, area in areas],
                               parameters={**settings, "source": self.dataset.source[:256]})
            self.labels = annotations(areas, x, y, 0., 1., (x[0], x[-1]))
            model = "Модельные тензоры. " if settings["tensor_method"] == "model" else ""
            omitted = settings["modes_without_tensors"]
            self.info.set(f"{model}Стокс · {len(areas)} мод с тензорами. " +
                          (f"Тензоров нет для {omitted} мод. " if omitted else "") +
                          ("Канал погашен выбором поляризации." if not any(y) else "Интенсивности в относительных единицах."))
        self.buttons()
        self.plot()

    def plot(self):
        c = self.canvas
        c.delete("all")
        if self.result is None:
            return
        x, y, bands = self.result["x"], self.result["y"], self.result["bands"]
        left, top = 62, 16
        right, bottom = c.winfo_width()-18, c.winfo_height()-45
        if bottom <= top or right <= left:
            return
        xhigh = x[-1] if x else max(b[0] for b in bands)*1.05
        yhigh = max(y, default=1.0) or 1.0
        def point(a, b):
            return left+(right-left)*a/xhigh, bottom-(bottom-top)*b/yhigh*.94
        c.create_line(left, top, left, bottom, right, bottom)
        for i in range(6):
            label = xhigh*i/5
            u, v = point(label, 0)
            c.create_line(u, v, u, v+5)
            c.create_text(u, v+15, text=f"{label:.0f}")
        c.create_text((left+right)/2, bottom+33, text="Волновое число, см⁻¹")
        if x:
            c.create_text(20, (top+bottom)/2, text="Интенсивность, отн. ед.", angle=90)
            c.create_line([coordinate for a,b in zip(x,y) for coordinate in point(a,b)], fill="#125c7d", width=2)
            for label in self.labels:
                c.create_text(*point(label.x, label.y), text=label.text, anchor="s", fill="#125c7d")
        else:
            for f, _, _ in bands:
                u, v = point(f, .74)
                c.create_line(u, bottom, u, v, fill="#125c7d")

    def export(self):
        dest = filedialog.asksaveasfilename(parent=self.root, defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if not dest:
            return
        result = self.result
        metadata = Path(dest).with_suffix(".parameters.json")
        if metadata.exists() and not messagebox.askyesno("Экспорт", "Заменить существующий файл параметров?", parent=self.root):
            return
        try:
            with Path(dest).open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                if result["kind"] == "spectrum":
                    writer.writerow(("shift_cm-1", "intensity"))
                    writer.writerows(zip(result["x"], result["y"]))
                else:
                    writer.writerow(("frequency_cm-1", "mode"))
                    writer.writerows((f, label) for f,label,_ in result["bands"])
            metadata.write_text(json.dumps(result["parameters"], ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Экспорт", str(exc), parent=self.root)

    def publish(self):
        output = {**self.result, "input": snapshot(self.dataset, self.result["parameters"])}
        try:
            self.destination.write_text(json.dumps(output, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Raman", str(exc), parent=self.root)
            return
        self.root.destroy()


def main(destination, can_publish):
    destination = Path(destination)
    project_input = destination.with_name("project-input.json")
    saved = json.loads(project_input.read_bytes()) if project_input.is_file() else []
    root = tk.Tk()
    Window(root, destination, can_publish, saved)
    root.mainloop()
