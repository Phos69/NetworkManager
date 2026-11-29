#ifndef AppVersion
#error AppVersion must be supplied by the build script
#endif
[Setup]
AppId=Phos69.NetworkManagerWeb
AppName=Network Manager Web
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}.0
AppPublisher=Phos69
AppPublisherURL=https://github.com/Phos69/NetworkManager
DefaultDirName={localappdata}\Programs\NetworkManagerWeb
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\NetworkManagerWeb.exe
OutputDir=..\dist
OutputBaseFilename=NetworkManager-{#AppVersion}-Windows-x64-Setup
Compression=lzma2/fast
SolidCompression=yes
[Files]
Source: "..\dist\NetworkManagerWeb.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}\licenses"; DestName: "NetworkManager.txt"
Source: "..\src\network_manager\assets\mdi\LICENSE"; DestDir: "{app}\licenses"; DestName: "MaterialDesignIcons.txt"
Source: "..\build\THIRD-PARTY.txt"; DestDir: "{app}\licenses"
[Icons]
Name: "{userprograms}\Network Manager Web"; Filename: "{app}\NetworkManagerWeb.exe"; WorkingDir: "{app}"
