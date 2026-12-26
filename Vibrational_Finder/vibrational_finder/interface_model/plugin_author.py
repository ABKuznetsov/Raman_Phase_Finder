"""Shared SDK selection and instructions for both desktops."""
from vibrational_finder.interface_model.language import current_language, tr
from vibrational_finder.plugin_host.author_sdk import AREAS, render_plugin_author_sdk

TITLE = "Create your own plugin"
MODES = ("With AI", "On your own")
INSTRUCTIONS = (
    "1. Select the areas your plugin needs.\n2. Copy the prompt and SDK into your AI chat. Describe your inputs and expected result.\n3. Review the files and permissions before installing the ZIP in the Plugin Center.",
    "1. Select areas and save the SDK.\n2. Follow the relevant contract, implement your method and test it on known data.\n3. For ZIP plugins, package the files and install the archive in the Plugin Center.",
)
LANGUAGES = ("ru", "en")


class SDKSelection:
    def __init__(self):
        self.language = current_language()
        self.language_names = ("Русский", "Английский") if self.language == "ru" else ("Russian", "English")
        self.keys = tuple(AREAS)
        self.selected = set()
        self.labels = tuple(f"{i}. {label[self.language == 'ru']}" for i, label in enumerate(AREAS.values(), 1))

    def toggle(self, key, checked):
        if key == "full":
            self.selected = set(self.keys) if checked else set()
        elif key in self.keys:
            (self.selected.add if checked else self.selected.discard)(key)
        else:
            raise ValueError(key)

    @property
    def all_selected(self):
        return len(self.selected) == len(self.keys)

    @property
    def count(self):
        return tr("Selected sections: {n} of {total}").format(n=len(self.selected), total=len(self.keys))

    def prompt(self):
        prompt = (
            "Создай плагин для Raman Phase Finder по приложенному SDK.\n"
            "Задача: [опишите задачу]\nВходные данные: [формат и единицы]\n"
            "Ожидаемый результат: [пример]\n"
            "Используй только описанные контракты. Если возможностей SDK недостаточно, объясни ограничение. "
            "Приложи исходники, инструкции по установке, перечень разрешений и контрольный пример. "
            "Для расширения в формате ZIP подготовь архив. Отдельно укажи, что удалось проверить."
            if self.language == "ru" else
            "Create a Raman Phase Finder plugin using the attached SDK.\n"
            "Task: [describe the task]\nInput: [format and units]\nExpected output: [example]\n"
            "Use only documented contracts and flag missing capabilities. Include source files, installation steps, "
            "required permissions and a test case. For ZIP plugins, prepare an archive. State what you tested."
        )
        prompt += ("\nВерни ZIP или единый блок исходного кода. Перед каждым файлом поставь отдельную строку "
                   "# file: plugin.json или # file: payload/__init__.py с точным путём. В plugin.json перечисли "
                   "файлы в sources без поля files. Упаковщик и пояснения оставь за пределами блока."
                   if self.language == "ru" else
                   "\nReturn a ZIP or one source block. Start each file with a separate # file: plugin.json "
                   "or # file: payload/__init__.py line using its exact path. Use sources instead of files in "
                   "plugin.json. Keep explanations and the packer outside the block.")
        return prompt + "\n\n" + render_plugin_author_sdk(self.selected, language=self.language)

CODE_HINT = ("Paste one code block with # file: plugin.json and # file: payload/__init__.py, "
             "or a single smooth, estimate or detect function taking (spectrum, parameters). "
             "Raman checks the archive without running the code.")
ZIP_BUTTON = "Open plugin ZIP…"
CODE_BUTTON = "Paste code…"
SAVE_ZIP = "Save ZIP…"
REVIEW = "Review and install…"
