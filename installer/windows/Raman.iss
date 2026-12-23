#ifndef Version
  #error Run build.ps1 to verify the components and build the launcher first.
#endif
#define Product "Raman Phase Finder"
#define Root "..\..\prog"
#define Bin "Raman Phase Finder.exe"
#define ProductId "{BB6EB3C8-27FC-4895-8B50-EC071AC21B55}"
#define ProjectProgId "RamanPhaseFinder.Project"

[Setup]
AppId={{#ProductId}
AppName={#Product}
AppVersion={#Version}
AppPublisher=Artem B. Kuznetsov
AppPublisherURL=https://github.com/ABKuznetsov/Raman_Phase_Finder
VersionInfoVersion={#Version}.0
VersionInfoDescription={#Product} Setup
DefaultDirName={autopf}\{#Product}
UsePreviousAppDir=not IsIsolated
DefaultGroupName={#Product}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\..\dist
OutputBaseFilename=Raman-Phase-Finder-{#Version}-Windows-x64-Setup
SetupIconFile={#Root}\icon.ico
UninstallDisplayIcon={app}\{#Bin}
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
ChangesAssociations=not IsIsolated
CloseApplications=no
RestartApplications=no
CreateUninstallRegKey=not IsIsolated
ShowLanguageDialog=yes
LanguageDetectionMethod=uilanguage
UsePreviousLanguage=no
DisableWelcomePage=no

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Messages]
ru.WelcomeLabel2=Программа [name/ver] будет установлена для всех пользователей компьютера. Личные настройки и кэш каждого пользователя хранятся в его папке AppData.%n%nВ комплект входят Python, Tk, научное ядро и два плагина — интерфейс Qt и русский язык. Плагины хранятся в общей папке plugins рядом с программой.%n%nВ Tk можно работать без интернета. Для Qt и дополнительных методов анализа может потребоваться загрузка библиотек.
en.WelcomeLabel2=Setup will install [name/ver] for all users. Personal settings and caches are stored in each user’s AppData folder.%n%nSetup includes Python, Tk, Scientific Core and two plugins for the Qt interface and Russian translation. Plugins are stored in the shared plugins folder next to the application.%n%nTk works offline. Qt and additional analysis methods may need to download libraries.

[CustomMessages]
en.UpdateTitle=Update Raman Phase Finder
ru.UpdateTitle=Обновление Raman Phase Finder
en.UpdateVersions=Installed version %1. Setup version %2.
ru.UpdateVersions=Установленная версия %1. Версия установщика %2.
en.UpdateDescription=Setup will update the program files in the existing folder. Save your project and close Raman before continuing.
ru.UpdateDescription=Установщик обновит файлы программы в текущей папке. Сохраните проект и закройте Raman перед продолжением.
en.UpdateReady=Raman Phase Finder will be updated in its existing folder.
ru.UpdateReady=Raman Phase Finder будет обновлён в текущей папке.
en.UpdateButton=&Update
ru.UpdateButton=&Обновить
en.UninstallShortcut=Uninstall Raman Phase Finder
ru.UninstallShortcut=Удалить Raman Phase Finder

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked; Check: not IsIsolated

[Files]
Source: "{#Launcher}"; DestDir: "{app}"; DestName: "{#Bin}"; Flags: ignoreversion
Source: "{#Root}\Vibrational_Finder\app.json"; DestDir: "{app}\Raman\Vibrational_Finder"; Flags: ignoreversion
Source: "{#Root}\Vibrational_Finder\vibrational_finder\*.py"; DestDir: "{app}\Raman\Vibrational_Finder\vibrational_finder"; Flags: ignoreversion recursesubdirs
Source: "{#Root}\Vibrational_Finder\vibrational_finder\resources\{#Core}"; DestDir: "{app}\Raman\Vibrational_Finder\vibrational_finder\resources"; Flags: ignoreversion
Source: "{#Root}\Vibrational_Finder\vibrational_finder\resources\plugin-author*.txt"; DestDir: "{app}\Raman\Vibrational_Finder\vibrational_finder\resources"; Flags: ignoreversion
Source: "{#Root}\Vibrational_Finder\vibrational_finder\resources\toolbar.png"; DestDir: "{app}\Raman\Vibrational_Finder\vibrational_finder\resources"; Flags: ignoreversion
Source: "{#Root}\toolkit\*.py"; Excludes: "*macos*"; DestDir: "{app}\Raman\toolkit"; Flags: ignoreversion
Source: "{#Root}\toolkit\native_python.ps1"; DestDir: "{app}\Raman\toolkit"; Flags: ignoreversion
Source: "{#Root}\toolkit\components.json"; DestDir: "{app}\Raman\toolkit"; Flags: ignoreversion
Source: "{#Root}\toolkit\manifest.json"; DestDir: "{app}\Raman\toolkit"; Flags: ignoreversion
Source: "{#Root}\toolkit\python-*.txt"; DestDir: "{app}\Raman\toolkit"; Flags: ignoreversion
Source: "{#Root}\icon.*"; DestDir: "{app}\Raman"; Flags: ignoreversion
Source: "{#Root}\pyproject.toml"; DestDir: "{app}\Raman"; Flags: ignoreversion
Source: "{#Root}\run_finder*.bat"; DestDir: "{app}\Raman"; Flags: ignoreversion
Source: "{#Root}\reference_template.json"; DestDir: "{app}\Raman"; Flags: ignoreversion
Source: "{#Root}\LICENSE"; DestDir: "{app}\Raman"; Flags: ignoreversion
Source: "{#Root}\README.md"; DestDir: "{app}\Raman"; Flags: ignoreversion
Source: "{#PluginDir}\Raman-qt-{#Version}.zip"; DestDir: "{app}\plugins"; Flags: ignoreversion
Source: "{#PluginDir}\Raman-ru-{#Version}.zip"; DestDir: "{app}\plugins"; Flags: ignoreversion
Source: "{#PluginInstaller}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Root}\toolkit\python.tar.gz"; DestDir: "{app}\Raman\toolkit"; Flags: ignoreversion nocompression

[INI]
Filename: "{app}\Raman\toolkit\installer.ini"; Section: "Setup"; Key: "Language"; String: "{language}"; Flags: uninsdeleteentry uninsdeletesectionifempty

[Icons]
Name: "{group}\{#Product}"; Filename: "{app}\{#Bin}"; WorkingDir: "{app}"; Check: not IsIsolated
Name: "{group}\{cm:UninstallShortcut}"; Filename: "{uninstallexe}"; WorkingDir: "{app}"; Check: not IsIsolated
Name: "{commondesktop}\{#Product}"; Filename: "{app}\{#Bin}"; WorkingDir: "{app}"; Tasks: desktopicon; Check: not IsIsolated

[InstallDelete]
Type: files; Name: "{group}\Настройка компонентов Raman.lnk"; Check: not IsIsolated
Type: files; Name: "{group}\Configure Raman components.lnk"; Check: not IsIsolated

[Registry]
Root: HKA; Subkey: "Software\Classes\.rpff\OpenWithProgids"; ValueType: string; ValueName: "{#ProjectProgId}"; ValueData: ""; Flags: uninsdeletevalue; Check: not IsIsolated
Root: HKA; Subkey: "Software\Classes\{#ProjectProgId}"; ValueType: string; ValueData: "Raman Phase Finder Project"; Flags: uninsdeletekey; Check: not IsIsolated
Root: HKA; Subkey: "Software\Classes\{#ProjectProgId}\DefaultIcon"; ValueType: string; ValueData: "{app}\{#Bin},0"; Check: not IsIsolated
Root: HKA; Subkey: "Software\Classes\{#ProjectProgId}\shell\open\command"; ValueType: string; ValueData: """{app}\{#Bin}"" ""%1"""; Check: not IsIsolated

[Run]
Filename: "{app}\{#Bin}"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#Product}}"; Flags: nowait postinstall skipifsilent runasoriginaluser; Check: not IsIsolated

[UninstallDelete]
Type: files; Name: "{app}\Raman\toolkit\installer.ini"

[Code]
const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#ProductId}_is1';
  LineBreak = #13#10;

var
  InstalledDir: String;

function IsIsolated: Boolean;
begin
  Result := ExpandConstant('{param:ISOLATED|0}') = '1';
end;

procedure InitializeWizard;
var
  PreviousDir, InstalledVersion: String;
begin
  if IsIsolated then
    Exit;
  PreviousDir := WizardForm.PrevAppDir;
  if (PreviousDir = '') or not FileExists(AddBackslash(PreviousDir) + '{#Bin}') then
    Exit;

  InstalledDir := RemoveBackslashUnlessRoot(PreviousDir);
  InstalledVersion := '—';
  RegQueryStringValue(HKLM64, UninstallKey, 'DisplayVersion', InstalledVersion);
  WizardForm.WelcomeLabel1.Caption := CustomMessage('UpdateTitle');
  WizardForm.WelcomeLabel2.Caption := FmtMessage(CustomMessage('UpdateVersions'), [InstalledVersion, '{#Version}']) +
    LineBreak + LineBreak + InstalledDir + LineBreak + LineBreak + CustomMessage('UpdateDescription');
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID <> wpReady) or (InstalledDir = '') then
    Exit;
  if CompareText(InstalledDir, RemoveBackslashUnlessRoot(WizardDirValue)) <> 0 then
    Exit;

  WizardForm.PageNameLabel.Caption := CustomMessage('UpdateTitle');
  WizardForm.PageDescriptionLabel.Caption := CustomMessage('UpdateReady');
  WizardForm.ReadyLabel.Caption := InstalledDir;
  WizardForm.NextButton.Caption := CustomMessage('UpdateButton');
end;
