"""Shared positions, accepted element symbols and search-filter ordering."""

from dataclasses import dataclass

from .commands import Command


def periodic_table_positions() -> list[tuple[str, int, int]]:
    return [
        ("H", 1, 1), ("He", 1, 18),
        ("Li", 2, 1), ("Be", 2, 2),
        ("B", 2, 13), ("C", 2, 14), ("N", 2, 15), ("O", 2, 16), ("F", 2, 17), ("Ne", 2, 18),
        ("Na", 3, 1), ("Mg", 3, 2),
        ("Al", 3, 13), ("Si", 3, 14), ("P", 3, 15), ("S", 3, 16), ("Cl", 3, 17), ("Ar", 3, 18),
        ("K", 4, 1), ("Ca", 4, 2), ("Sc", 4, 3), ("Ti", 4, 4), ("V", 4, 5),
        ("Cr", 4, 6), ("Mn", 4, 7), ("Fe", 4, 8), ("Co", 4, 9), ("Ni", 4, 10),
        ("Cu", 4, 11), ("Zn", 4, 12), ("Ga", 4, 13), ("Ge", 4, 14), ("As", 4, 15),
        ("Se", 4, 16), ("Br", 4, 17), ("Kr", 4, 18),
        ("Rb", 5, 1), ("Sr", 5, 2), ("Y", 5, 3), ("Zr", 5, 4), ("Nb", 5, 5),
        ("Mo", 5, 6), ("Tc", 5, 7), ("Ru", 5, 8), ("Rh", 5, 9), ("Pd", 5, 10),
        ("Ag", 5, 11), ("Cd", 5, 12), ("In", 5, 13), ("Sn", 5, 14), ("Sb", 5, 15),
        ("Te", 5, 16), ("I", 5, 17), ("Xe", 5, 18),
        ("Cs", 6, 1), ("Ba", 6, 2), ("La", 6, 3), ("Hf", 6, 4), ("Ta", 6, 5),
        ("W", 6, 6), ("Re", 6, 7), ("Os", 6, 8), ("Ir", 6, 9), ("Pt", 6, 10),
        ("Au", 6, 11), ("Hg", 6, 12), ("Tl", 6, 13), ("Pb", 6, 14), ("Bi", 6, 15),
        ("Po", 6, 16), ("At", 6, 17), ("Rn", 6, 18),
        ("Fr", 7, 1), ("Ra", 7, 2), ("Ac", 7, 3), ("Rf", 7, 4), ("Db", 7, 5),
        ("Sg", 7, 6), ("Bh", 7, 7), ("Hs", 7, 8), ("Mt", 7, 9), ("Ds", 7, 10),
        ("Rg", 7, 11), ("Cn", 7, 12), ("Nh", 7, 13), ("Fl", 7, 14), ("Mc", 7, 15),
        ("Lv", 7, 16), ("Ts", 7, 17), ("Og", 7, 18),
    ]


def lanthanides() -> list[str]:
    return ["Ce", "Pr", "Nd", "Pm", "Sm", "Eu", "Gd", "Tb", "Dy", "Ho", "Er", "Tm", "Yb", "Lu"]


def actinides() -> list[str]:
    return ["Th", "Pa", "U", "Np", "Pu", "Am", "Cm", "Bk", "Cf", "Es", "Fm", "Md", "No", "Lr"]


_ELEMENT_SORT_ORDER: dict[str, int] | None = None


def element_sort_key(symbol: str) -> int:
    global _ELEMENT_SORT_ORDER
    if _ELEMENT_SORT_ORDER is None:
        order = [item[0] for item in periodic_table_positions()] + lanthanides() + actinides()
        _ELEMENT_SORT_ORDER = {element: index for index, element in enumerate(order)}
    return _ELEMENT_SORT_ORDER.get(symbol, len(_ELEMENT_SORT_ORDER))


ELEMENT_SYMBOLS = tuple(symbol for symbol, _, _ in periodic_table_positions()) + tuple(lanthanides() + actinides())


@dataclass
class ElementFilter:
    states: dict[str, str]
    required: list[str]
    exclude_others: bool

    @classmethod
    def read(cls, ui):
        states = {str(symbol): str(state) for symbol, state in ui.element_states.items()
                  if state in ("required", "excluded")}
        order = [str(symbol) for symbol in ui.selected_element_order if states.get(str(symbol)) == "required"]
        exclude = bool(ui.exclude_all_other_elements)
        if not states and ui.composition_elements:
            order = list(dict.fromkeys(str(item) for item in ui.composition_elements))
            states = dict.fromkeys(order, "required")
            if ui.composition_mode == "only":
                exclude = True
                for symbol in ELEMENT_SYMBOLS:
                    states.setdefault(symbol, "excluded")
        return cls(states, order, exclude)

    def change(self, command, value):
        if command is Command.CLEAR_SEARCH:
            self.states.clear()
            self.required.clear()
            self.exclude_others = False
            return
        if command is Command.TOGGLE_EXCLUSIONS:
            self.exclude_others = not self.exclude_others
            if self.exclude_others:
                for symbol in ELEMENT_SYMBOLS:
                    self.states.setdefault(symbol, "excluded")
            else:
                self.states = {s: v for s, v in self.states.items() if v != "excluded"}
            return
        if command is Command.PAINT_ELEMENTS:
            symbols, state = value
        else:
            symbols = (value,)
            state = "required" if command is Command.REQUIRE_ELEMENT else "excluded"
            if self.states.get(value) == state:
                state = "neutral"
        for symbol in symbols:
            if state == "neutral":
                self.states.pop(symbol, None)
            else:
                self.states[symbol] = state
            if state == "required" and symbol not in self.required:
                self.required.append(symbol)
            elif state != "required" and symbol in self.required:
                self.required.remove(symbol)

    def store(self, document):
        ui = document.state.ui
        ui.selected_element_order = self.required
        ui.element_states = self.states
        ui.exclude_all_other_elements = self.exclude_others
        ui.composition_mode = "only" if self.exclude_others else "contains"
        ui.composition_elements = list(self.required)
        document.mark_changed()
