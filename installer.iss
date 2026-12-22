#define AppSource SourcePath
#ifndef ModelSource
  #error Pass -dModelSource=<path-to-official_models> to ISCC
#endif
#ifndef PackageSource
  #error Pass -dPackageSource=<path-to-site-packages> to ISCC
#endif

[Setup]
AppId={{78DD7F4A-3F04-42AC-BF71-881D274B76B2}
AppName=OCR转换器
AppVersion=1.5.3
AppPublisher=OCR转换器
DefaultDirName={autopf}\OCRConverter
DefaultGroupName=OCR转换器
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#AppSource}\交付
OutputBaseFilename=OCR转换器-离线安装包-1.5.3
Compression=lzma2/fast
SolidCompression=no
DiskSpanning=no
WizardStyle=modern
UninstallDisplayIcon={app}\resources\app\assets\ocr-icon.ico
SetupIconFile={#AppSource}\desktop_electron\assets\ocr-icon.ico
SetupLogging=yes

[Languages]
Name: "chinesesimp"; MessagesFile: "{#AppSource}\ChineseSimplified.isl"

[Code]
function NextButtonClick(CurPageID: Integer): Boolean;
var
  Dir: String;
  I: Integer;
begin
  Result := True;
  if CurPageID <> wpSelectDir then
    Exit;
  Dir := WizardDirValue;
  for I := 1 to Length(Dir) do
    if Ord(Dir[I]) > 127 then
    begin
      MsgBox('OCR 引擎暂不支持中文安装路径。请选用 D:\OCRConverter 等只含英文、数字的目录。', mbError, MB_OK);
      Result := False;
      Exit;
    end;
end;

[Files]
Source: "{#AppSource}\desktop_dist\OCRConverterWorkbench\*"; DestDir: "{app}"; Excludes: "resources\app\*"; Flags: recursesubdirs createallsubdirs
Source: "{#AppSource}\desktop_electron\*.js"; DestDir: "{app}\resources\app"
Source: "{#AppSource}\desktop_electron\*.css"; DestDir: "{app}\resources\app"
Source: "{#AppSource}\desktop_electron\index.html"; DestDir: "{app}\resources\app"
Source: "{#AppSource}\desktop_electron\package.json"; DestDir: "{app}\resources\app"
Source: "{#AppSource}\desktop_electron\assets\ocr-icon.*"; DestDir: "{app}\resources\app\assets"
Source: "{#AppSource}\runtime_seed\*"; DestDir: "{app}\runtime"; Flags: recursesubdirs createallsubdirs
Source: "{#PackageSource}\*"; DestDir: "{app}\runtime\Lib\site-packages"; Excludes: "__pycache__,*.pyc,*.pyo,tests"; Flags: recursesubdirs createallsubdirs
Source: "{#ModelSource}\*"; DestDir: "{app}\app\models\official_models"; Excludes: ".cache,.gitattributes"; Flags: recursesubdirs createallsubdirs
Source: "{#AppSource}\worker_cli.py"; DestDir: "{app}\app"
Source: "{#AppSource}\pdf_tasks.py"; DestDir: "{app}\app"
Source: "{#AppSource}\document_enhance.py"; DestDir: "{app}\app"
Source: "{#AppSource}\ppt_tasks.py"; DestDir: "{app}\app"
Source: "{#AppSource}\text_tasks.py"; DestDir: "{app}\app"
Source: "{#AppSource}\rebuild_mvp.py"; DestDir: "{app}\app"
Source: "{#AppSource}\layout_rebuild.py"; DestDir: "{app}\app"
Source: "{#AppSource}\appearance_word.py"; DestDir: "{app}\app"
Source: "{#AppSource}\README_交付.md"; DestDir: "{app}"
Source: "{#AppSource}\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Dirs]
Name: "{commonappdata}\OCRConverter\cache"; Permissions: users-modify
Name: "{commonappdata}\OCRConverter\work"; Permissions: users-modify

[Icons]
Name: "{group}\OCR转换器"; Filename: "{app}\OCRConverter.exe"; IconFilename: "{app}\resources\app\assets\ocr-icon.ico"
Name: "{autodesktop}\OCR转换器"; Filename: "{app}\OCRConverter.exe"; IconFilename: "{app}\resources\app\assets\ocr-icon.ico"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "其他选项："

[Run]
Filename: "{tmp}\vc_redist.x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "正在安装 Windows 运行库…"; Flags: runhidden waituntilterminated
Filename: "{app}\OCRConverter.exe"; Description: "启动 OCR转换器"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{commonappdata}\OCRConverter\cache"
Type: filesandordirs; Name: "{commonappdata}\OCRConverter\work"
