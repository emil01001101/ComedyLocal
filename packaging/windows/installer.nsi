; The installation program. Built by build.py, which defines VERSION, SOURCE, OUTPUT and SIZE_KB.

Unicode true
!include MUI2.nsh
!include x64.nsh
!include WinVer.nsh
!include LogicLib.nsh
!include FileFunc.nsh

!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\ComedyLocal"
!define RUN "Software\Microsoft\Windows\CurrentVersion\Run"

Name "ComedyLocal"
OutFile "${OUTPUT}"
InstallDir "$PROGRAMFILES64\ComedyLocal"
RequestExecutionLevel admin
!ifdef QUICK
SetCompressor zlib
!else
SetCompressor /SOLID lzma
SetCompressorDictSize 128        ; ffmpeg.exe and ffprobe.exe are nearly the same: packed as one
!endif
ManifestDPIAware true
BrandingText "ComedyLocal ${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey ProductName "ComedyLocal"
VIAddVersionKey ProductVersion "${VERSION}"
VIAddVersionKey FileVersion "${VERSION}"
VIAddVersionKey FileDescription "ComedyLocal installation"
VIAddVersionKey LegalCopyright "MIT licence"

!define MUI_ICON "${SOURCE}\comedylocal\desktop\images\app.ico"
!define MUI_UNICON "${SOURCE}\comedylocal\desktop\images\app.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "ComedyLocal ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "Your shows as a live TV channel in your home network.$\r$\n$\r$\nThis installs the channel as a Windows service, so that it runs by itself, and an app with an icon beside the clock to look after it. Everything it needs is included.$\r$\n$\r$\nAn earlier version is replaced. Your settings stay."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "ComedyLocal is installed"
!define MUI_FINISHPAGE_TEXT "Open it, choose the folders with your shows, and the channel goes on air."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Open ComedyLocal"
!define MUI_FINISHPAGE_RUN_FUNCTION OpenApp
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE English

Function .onInit
  ${IfNot} ${RunningX64}
  ${OrIfNot} ${AtLeastWin10}
  ${OrIfNot} ${AtLeastBuild} 17763
    MessageBox MB_ICONSTOP "ComedyLocal needs Windows 11, or a current 64-bit Windows 10." /SD IDOK
    SetErrorLevel 2
    Quit
  ${EndIf}
  SetRegView 64
  SetShellVarContext all
FunctionEnd

Function un.onInit
  SetRegView 64
  SetShellVarContext all
FunctionEnd

; The app runs as whoever is signed in, not as administrator like this program.
Function OpenApp
  Exec '"$WINDIR\explorer.exe" "$INSTDIR\ComedyLocal.exe"'
FunctionEnd

; Files in use cannot be replaced: the app and the service end first.
!macro END_EVERYTHING
  ${If} ${FileExists} "$INSTDIR\ComedyLocal.exe"
    DetailPrint "Closing ComedyLocal"
    ExecWait '"$INSTDIR\ComedyLocal.exe" --quit'
    nsExec::Exec '"$SYSDIR\net.exe" stop ComedyLocal'
    Pop $0
    Sleep 1000
    ; The app of another person who is signed in too, or a service that hangs.
    nsExec::Exec '"$SYSDIR\taskkill.exe" /F /T /IM ComedyLocal.exe'
    Pop $0
    nsExec::Exec '"$SYSDIR\taskkill.exe" /F /T /IM ComedyLocalService.exe'
    Pop $0
    Sleep 500
  ${EndIf}
!macroend

!macro REMOVE_PROGRAM
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\comedylocal"
  RMDir /r "$INSTDIR\assets"
  RMDir /r "$INSTDIR\ffmpeg"
  RMDir /r "$INSTDIR\licences"
  Delete "$INSTDIR\ComedyLocal.exe"
  Delete "$INSTDIR\ComedyLocalService.exe"
!macroend

Section "ComedyLocal"
  !insertmacro END_EVERYTHING
  ${If} ${FileExists} "$INSTDIR\ComedyLocal.exe"
    !insertmacro REMOVE_PROGRAM
  ${EndIf}
  SetOutPath "$INSTDIR"
  File /r "${SOURCE}\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  CreateShortcut "$SMPROGRAMS\ComedyLocal.lnk" "$INSTDIR\ComedyLocal.exe"
  WriteRegStr HKLM "${RUN}" "ComedyLocal" '"$INSTDIR\ComedyLocal.exe" --tray'
  WriteRegStr HKLM "${KEY}" "DisplayName" "ComedyLocal"
  WriteRegStr HKLM "${KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKLM "${KEY}" "DisplayIcon" "$INSTDIR\ComedyLocal.exe"
  WriteRegStr HKLM "${KEY}" "Publisher" "ComedyLocal"
  WriteRegStr HKLM "${KEY}" "URLInfoAbout" "https://github.com/emil01001101/ComedyLocal"
  WriteRegStr HKLM "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKLM "${KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKLM "${KEY}" "EstimatedSize" ${SIZE_KB}
  WriteRegDWORD HKLM "${KEY}" "NoModify" 1
  WriteRegDWORD HKLM "${KEY}" "NoRepair" 1

  DetailPrint "Setting up the service"
  ClearErrors
  ExecWait '"$INSTDIR\ComedyLocal.exe" --admin install' $0
  ${If} ${Errors}
  ${OrIf} $0 <> 0
    SetErrorLevel 3
    MessageBox MB_ICONEXCLAMATION "The files were copied, but the service could not be set up. The reason is in this file:$\r$\n$\r$\n$APPDATA\ComedyLocal\last-change.json" /SD IDOK
  ${EndIf}
SectionEnd

Section "Uninstall"
  ${IfNot} ${FileExists} "$INSTDIR\ComedyLocal.exe"
    Abort "ComedyLocal is not in this folder."
  ${EndIf}
  DetailPrint "Removing the service"
  ExecWait '"$INSTDIR\ComedyLocal.exe" --quit'
  ExecWait '"$INSTDIR\ComedyLocal.exe" --admin uninstall'
  !insertmacro END_EVERYTHING
  !insertmacro REMOVE_PROGRAM
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\ComedyLocal.lnk"
  DeleteRegValue HKLM "${RUN}" "ComedyLocal"
  DeleteRegKey HKLM "${KEY}"
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Delete your settings and the progress of the channel too?$\r$\n$\r$\nYour shows are never touched." /SD IDNO IDNO keep
    RMDir /r "$APPDATA\ComedyLocal"
    DeleteRegKey HKCU "Software\ComedyLocal"
  keep:
SectionEnd
