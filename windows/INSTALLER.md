# Freefall Windows 安装包（WiX MSI）

本文说明如何用 WiX 3.14.1 把 `windows\dist\Freefall`（PyInstaller onedir：`Freefall.exe` + `_internal\`）打成
可升级、可静默安装/卸载的 MSI，并可选地对 exe 与 MSI 做 Authenticode 签名。

## 产物与文件

| 文件 | 说明 |
| --- | --- |
| `windows\dist\Freefall-Windows-x64.msi` | 安装包，默认输出（`build_msi.ps1 -Out` 可改） |
| `windows\build_msi.ps1` | 一键构建：自动取 WiX、生成 wxs、candle/light 编译、打印摘要 |
| `windows\msi.py` | 仅用标准库，从 dist 目录生成 WiX 源（每个文件一个 Component，确定性 GUID） |
| `windows\installer\Freefall.wxs.in` | WiX v3 源模板（Product、per-user 目录、快捷方式、Feature、ARP 元数据） |
| `windows\installer\freefall.ico` | 安装包图标（复制自 `windows\assets\freefall.ico`） |
| `windows\sign.ps1` | 对 exe / MSI 签名并验证，默认自签名证书，可换 PFX/已装证书 |
| `windows\build\msi\` | 构建中间物（`Freefall.wxs`、`.wixobj`、`candle.log`、`light.log`、`Freefall.meta.json`） |
| `windows\.tools\wix314\` | 自动下载的 WiX 工具链缓存（不提交也无妨，可删） |

## 构建

```powershell
# 1. 先有 exe（主代理负责）
pwsh -File windows\build.ps1

# 2. 可选：先给 exe 签名，这样 MSI 里打包进去的也是已签名 exe
pwsh -File windows\sign.ps1 -Files windows\dist\Freefall\Freefall.exe
#    （sign.ps1 还会重压已存在的 zip，让 zip 里也是已签名 exe；-NoZipPackage 跳过）

# 3. 生成 MSI（默认版本读 src\freefall\__init__.py 的 __version__）
pwsh -File windows\build_msi.ps1
# 或：pwsh -File windows\build_msi.ps1 -Version 0.2.0 -Dist windows\dist\Freefall -Out windows\dist\Freefall-0.2.0-x64.msi

# 4. 给 MSI 签名（sign.ps1 默认同时签 exe 和 MSI，重复运行是幂等的）
pwsh -File windows\sign.ps1
```

`build_msi.ps1` 参数：`-Dist`（默认 `windows\dist\Freefall`）、`-Out`（默认 `windows\dist\Freefall-Windows-x64.msi`）、
`-Version`（默认 `__version__`；MSI ProductVersion 只接受数字 `x.y.z`，`0.1.0.dev1` 这类后缀会被舍弃并给出警告）、
`-WixDir`（默认 `windows\.tools\wix314`）、`-Python`（默认 `.venv\Scripts\python.exe`，否则 PATH 里的 python）。

### WiX 自动下载（本机无 WiX、无 .NET SDK）

- 来源：GitHub Release `wixtoolset/wix3` 标签 `wix3141rtm` 的 `wix314-binaries.zip`（41,297,555 字节）
  `https://github.com/wixtoolset/wix3/releases/download/wix3141rtm/wix314-binaries.zip`
- SHA-256（脚本内已固定并校验）：`6AC824E1642D6F7277D0ED7EA09411A508F6116BA6FAE0AA5F2C7DAA2FF43D31`
- 解压到 `windows\.tools\wix314\`，包含 `candle.exe` / `light.exe` / `heat.exe` 等（版本 3.14.1.8722，只依赖系统自带的 .NET Framework，不需要 .NET SDK）。
- 首次运行 `build_msi.ps1` 自动 `Invoke-WebRequest` 下载并解压；之后直接复用缓存，不重复下载。也可 `-WixDir <目录>` 指向已有 WiX。

### 打包内容与安装行为（per-user，无需管理员）

安装范围选的是 **per-user**，不写 HKLM 业务键、不需要管理员：

- 文件：`%LOCALAPPDATA%\Programs\Freefall\Freefall.exe` 与 `%LOCALAPPDATA%\Programs\Freefall\_internal\...`（全部 1088 个文件，含 1087 个 `_internal` 文件）；
- 开始菜单：`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Freefall\Freefall.lnk` → `[INSTALLDIR]Freefall.exe`，图标取 MSI Icon 表；
- 桌面：`Desktop\Freefall.lnk`（Feature `DesktopShortcut`，默认安装；不想建桌面快捷方式用 `msiexec /i ... /qn ADDLOCAL=Main`）；
- 卸载：Apps & Features 里的 “Freefall” 条目或 `msiexec /x`（无单独 uninstaller）；
- `Package`：`InstallScope="perUser"` `InstallPrivileges="limited"`（UAC compliant，不触发提权），`ALLUSERS` 不写（即空）；
- `Package/@Platform="x64"`，candle `-arch x64`；
- 升级：`UpgradeCode` 固定 `{5D1B96C5-DA5F-3251-9B4D-5BB7EADCB125}`，`MajorUpgrade` 已启用；`ProductCode` 由版本号确定性推导（0.1.0 → `{5309AF7B-151F-3927-93A1-15266DFC9C4A}`），同一版本重复构建不变、换版本自动变化（MajorUpgrade 需要 ProductCode 变）。
- 组件 GUID：`MD5("freefall.component." + 相对路径小写)` → UUID，稳定可重现；文件 Id/目录 Id/组件 Id 同样由路径哈希得到（`Freefall.exe` 固定为 `fil_exe`/`cmp_exe`）。
- ARP 元数据：`ARPADDREVISION=1`、`ARPPRODUCTICON=FreefallIcon`、`ARPICON=FreefallIcon`、`Manufacturer=Freefall`、`ProductVersion`。
- light 校验：该 per-user 包关闭 `ICE38`、`ICE64`、`ICE91`（per-user-profile 规则，对纯 per-user 包不适用）；未抑制的 ICE 校验（含 ICE69）为 0 警告。
- 实测备注：在**已提升**的 PowerShell 里运行 `msiexec /i ... /qn` 时，产品注册数据仍在当前用户 SID 下（`HKLM\...\Installer\UserData\S-1-5-21-...-1001\Products\...`），文件进 `%LOCALAPPDATA%`；只是卸载注册表键由提升的 msiexec 写到了 `HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\{ProductCode}`。普通（非提升）用户安装时为 HKCU 条目。两种情况下安装/卸载行为一致。
- 从提升的 shell 直接运行本脚本测试时，MSI 并没有绕过 per-user 安装数据 / 文件位置，只是 ARP 注册表键位置随权限变化；这不是 per-machine 安装。

## 安装 / 卸载命令

```powershell
# 静默安装（per-user，不需要管理员）
msiexec /i "windows\dist\Freefall-Windows-x64.msi" /qn

# 静默安装，不创建桌面快捷方式（只装主 Feature）
msiexec /i "windows\dist\Freefall-Windows-x64.msi" /qn ADDLOCAL=Main

# 静默卸载（用 MSI 或 ProductCode 都可以；本版本 ProductCode 见上）
msiexec /x "windows\dist\Freefall-Windows-x64.msi" /qn
msiexec /x {5309AF7B-151F-3927-93A1-15266DFC9C4A} /qn

# 加日志排查
msiexec /i "windows\dist\Freefall-Windows-x64.msi" /qn /l*v install.log
```

## 签名（sign.ps1）

```powershell
# 默认：自动复用/创建当前用户的 CN=Freefall Local Build 代码签名证书（Cert:\CurrentUser\My），
# 用 Windows SDK 的 signtool.exe（默认找最新 10.x x64，实测 10.0.26100.0）签 exe + MSI。
pwsh -File windows\sign.ps1

# 只签一个文件 / 自己指定文件
pwsh -File windows\sign.ps1 -Files windows\dist\Freefall-Windows-x64.msi

# 用真实证书（PFX）
pwsh -File windows\sign.ps1 -PfxPath .\freefall.pfx -PfxPassword <PASSWORD>

# 用已装证书
pwsh -File windows\sign.ps1 -Thumbprint <CERT_SHA1_THUMBPRINT>

# 其它开关：-Subject <CN=...>、-Signtool <signtool.exe>、-TimestampUrl <url>、-NoTimestamp、-NoVerify
```

签名参数：`signtool sign /fd sha256`，优先 RFC 3161 时间戳 `/tr http://timestamp.digicert.com /td sha256`；
失败则回退 `/t http://timestamp.digicert.com`；再失败或时间戳服务器 4 秒内不可达时**不卡死**，直接无时间戳签名并给出警告。
每次运行都会依次尝试并打印：`Successfully signed`、`Get-AuthenticodeSignature` 的 Status/StatusMessage、时间戳证书、`signtool verify /pa /v` 关键行。
脚本幂等：重复运行复用同一证书并重新签名（覆盖旧签名），不会每次新建证书。

### 自签名证书注意

- 默认生成的是**自签名**代码签名证书（Subject `CN=Freefall Local Build`，RSA 2048 / SHA-256，有效期 3 年，`Cert:\CurrentUser\My`，带私钥）。
- 其他机器**默认不受信任**；本机不导入根证书时也一样：
  - `Get-AuthenticodeSignature` → `Status=UnknownError`，`StatusMessage`：`已处理证书链，但是在不受信任提供程序信任的根证书中终止。`
  - `signtool verify /pa /v` → `Number of errors: 1`，`SignTool Error: A certificate chain processed, but terminated in a root certificate which is not trusted by the trust provider.`
  - 这是自签名链不受信的正常结果（签名本身成功：`Number of files successfully Signed: 1`）；脚本仅在这种“自签名 + UnknownError”情况下视为预期并退出 0；用真实证书时 verify 失败会报错退出非零。
- 本机想让它显示为可信：在一个**交互式**桌面会话里把公钥证书导入 `Cert:\CurrentUser\Root`（该导入在非交互会话里会报“此操作中不允许使用 UI”，所以脚本没有自动做）：
  ```powershell
  $c = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert | Where-Object Subject -eq 'CN=Freefall Local Build'
  Export-Certificate -Cert $c -FilePath $env:TEMP\freefall-local-build.cer
  Import-Certificate -FilePath $env:TEMP\freefall-local-build.cer -CertStoreLocation Cert:\CurrentUser\Root
  ```
- 删除本机测试证书（My 和 Root 两处都删）：
  ```powershell
  Get-ChildItem Cert:\CurrentUser\My, Cert:\CurrentUser\Root |
      Where-Object Subject -eq 'CN=Freefall Local Build' | Remove-Item
  ```
- 用 `-PfxPath` 传入的如果也是自签名证书（Subject == Issuer），同样按“自签名预期”处理；真实受信证书若 verify 失败则会报错退出非零。
- 正式分发请换成受公共信任的代码签名证书（PFX 或已装证书）；自签名只用于本地构建验证。
- 若要让 MSI 里内嵌的 `Freefall.exe` 也是已签名的：先 `sign.ps1 -Files ...\Freefall.exe` → `build_msi.ps1` → `sign.ps1`（签 exe+MSI，幂等）；给 MSI 签名后不要再重新构建，否则签名会失效。

## 本机实测记录（2026-12-16，Windows 11，pwsh 7.6.7）

- WiX 下载：`wix314-binaries.zip` 41,297,555 字节，SHA-256 `6AC824E1642D6F7277D0ED7EA09411A508F6116BA6FAE0AA5F2C7DAA2FF43D31`，解压到 `windows\.tools\wix314`；`candle.exe -?` 输出 `Windows Installer XML Toolset Compiler version 3.14.1.8722`。
- 构建：`build_msi.ps1` 退出码 0：`files: 1088 files / 1091 components`，`size: 29274112 bytes (27.9 MB)`（已签名后的 MSI；未签名 29,264,745 字节），`sha256: EABC38D2597A61464EDC1ED98A6D12DB9CE6F786CB435D698CA45B568D0DCC70`。
- 安装：`msiexec /i "...\Freefall-Windows-x64.msi" /qn` 退出码 0，日志 `Product: Freefall -- Installation completed successfully.`；`%LOCALAPPDATA%\Programs\Freefall\Freefall.exe` 存在，文件数 1088（`_internal` 1087），开始菜单与桌面快捷方式都存在且目标为 `C:\Users\zyq66\AppData\Local\Programs\Freefall\Freefall.exe`，ARP 条目 `DisplayName=Freefall DisplayVersion=0.1.0 Publisher=Freefall`。
- 卸载：`msiexec /x "...\Freefall-Windows-x64.msi" /qn` 退出码 0，日志 `Product: Freefall -- Removal completed successfully.`；安装目录、两个快捷方式、ARP 条目均被移除。
- 签名：exe 与 MSI 均 `Successfully signed`，时间戳 `CN=DigiCert SHA256 RSA4096 Timestamp Responder 2026 1`；`Get-AuthenticodeSignature` 两者 `Status=UnknownError`，`StatusMessage=已处理证书链，但是在不受信任提供程序信任的根证书中终止。`；`signtool verify /pa /v` 对 MSI 输出 `Issued to: Freefall Local Build`、`SHA1 hash: 9EADC81A2C1B82B24462A1EC406697D07F35038B`、`Number of errors: 1` 与 untrusted root 错误（自签名预期）。

## 清理

- 安装测试后已 `msiexec /x` 卸载，安装目录/快捷方式/ARP 条目均已清理。
- WiX 缓存 `windows\.tools\wix314`（约 100 MB 解压后）可随时删除，下次构建会自动重新下载；它不在 `.gitignore` 里，提交前请勿 `git add .tools`。
- 中间产物 `windows\build\msi\` 已被 `.gitignore` 的 `build/` 覆盖。
