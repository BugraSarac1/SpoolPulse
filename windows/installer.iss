; SpoolPulse - Windows installer (Inno Setup 6)
;
; Built by windows\build-installer.ps1 after PyInstaller has produced dist\SpoolPulse\:
;   iscc /DAppVersion=1.2.0 /DAppVersionNumeric=1.2.0.0 windows\installer.iss   ->  dist\SpoolPulse-Setup.exe
;
; Per-user install, no administrator rights: the program goes to %LOCALAPPDATA%\Programs\SpoolPulse.
; The user's data (database, thumbnails, .env, logs) lives in %LOCALAPPDATA%\SpoolPulse; the uninstaller
; keeps it unless the user chooses to delete it.

#ifndef AppVersion
  #define AppVersion "1.1.0"
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric "1.1.0.0"
#endif
#define AppName "SpoolPulse"
#define AppExe "SpoolPulse.exe"
#define AppPublisher "SpoolPulse contributors"
#define AppURL "https://github.com/BugraSarac1/SpoolPulse"
; launcher.py holds this mutex while the tray app runs
#define AppMutexName "SpoolPulseTrayMutex"

[Setup]
AppId={{0E542618-8B04-4F0D-A8F6-9B11520A53DF}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppURL}/releases
VersionInfoVersion={#AppVersionNumeric}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
; no admin rights / UAC prompt: {autopf} = %LOCALAPPDATA%\Programs
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
LicenseFile=..\LICENSE
WizardStyle=modern
SetupIconFile=..\build\windows\SpoolPulse.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir=..\dist
OutputBaseFilename=SpoolPulse-Setup
Compression=lzma2/max
SolidCompression=yes
; ask to close a running SpoolPulse before installing / uninstalling
AppMutex={#AppMutexName}
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=auto
MinVersion=10.0
#if VER >= EncodeVer(6, 3, 0)
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#else
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[CustomMessages]
english.AppComment=Filament & print tracker for Bambu Lab printers
turkish.AppComment=Bambu Lab yazıcılar için filament ve baskı takibi
english.DeleteUserData=Also delete your SpoolPulse data (spools, print history, thumbnails and settings)?%n%n%1%n%nChoose No to keep it for a later reinstall.
turkish.DeleteUserData=SpoolPulse verileriniz de (makaralar, baskı geçmişi, önizlemeler ve ayarlar) silinsin mi?%n%n%1%n%nDaha sonra yeniden kurduğunuzda kullanmak üzere saklamak için Hayır'ı seçin.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\SpoolPulse\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "{cm:AppComment}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "{cm:AppComment}"; Tasks: desktopicon

[Registry]
; "Start with Windows" is switched on from the tray menu (HKCU Run). Leave it alone on install/upgrade,
; remove it on uninstall.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "{#AppName}"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; launcher.py writes its port here while running (inside the data folder, not the program folder)
Type: files; Name: "{localappdata}\{#AppName}\launcher.json"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\{#AppName}');
    if DirExists(DataDir) and (not UninstallSilent) then
      if MsgBox(FmtMessage(CustomMessage('DeleteUserData'), [DataDir]), mbConfirmation,
                MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
