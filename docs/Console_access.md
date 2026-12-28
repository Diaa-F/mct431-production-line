> **Discussion setup** — [Two-hotspot demonstration](Discussion_hotspots.md). B joins the iPhone, the Lenovo runs both network interfaces and the gateway stays on 192.168.137.1. Check the route before Start.

# Start the secured operator console

Open phase2 in Antigravity and use the PowerShell terminal. Keep both hotspots active. The dashboard uses HTTPS on port 8000. The broker uses MQTTS on 8883. The inspection and OTA connection stays on 5000.

## One-time browser trust

These services use a project certificate authority (CA). Its private signing key was discarded after issuing the two service certificates. The project has not changed Windows trust settings. Trusting a CA changes the current user's trust store across applications. Only do this on a computer you administer after checking the public certificate against the original on the gateway. A second computer is outside the current test scope.

Run the following in phase2 to inspect the project CA. These commands do not add trust.

```powershell
$ca = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new((Resolve-Path .\config\console-ca.local.pem).Path)
$ca | Format-List Subject,Issuer,Thumbprint,NotAfter
```

If you choose to trust that verified CA on your account, use the following separate command. The temporary .cer is public. Keep the thumbprint for later removal.

```powershell
[IO.File]::WriteAllBytes((Join-Path $PWD '.local\MCT431-console.cer'),$ca.RawData)
Import-Certificate -FilePath .\.local\MCT431-console.cer -CertStoreLocation Cert:\CurrentUser\Root
```

Restart the browser after importing. Confirm a valid connection for the exact URL before entering a password. Never click through a certificate warning. To withdraw trust later, open certmgr.msc, navigate to the trusted root certificates and remove only the MCT431 local console CA with the exact thumbprint you verified. Do not install unrelated certificates or copy any private key. See https://learn.microsoft.com/en-us/powershell/module/pki/import-certificate for Windows import behavior.

## Run and sign in

```powershell
powershell -ExecutionPolicy Bypass -File .\run-production.ps1
```

Visit https://127.0.0.1:8000 in the local browser. The username is operator. Read the generated password privately from config/dashboard.local.key. Do not project the file, paste its contents into chat, or distribute it with reports. No password is stored in the reports or evidence ZIP. The MQTT terminal uses a different credential.

In a second terminal check the broker with the following command. It verifies the project CA directly.

```powershell
.\.local\bench\Scripts\python.exe -B operator/mqtt_operator.py status
```

If you sign out during a batch, the gateway continues. Sign back in and check the current state. Wait for IDLE, export the results and stop the gateway with Ctrl+C after the demonstration. The one-time provisioning scripts must not be run on an existing pair.

## Verification

The browser test used an isolated profile pinned to the local web certificate. The Python HTTPS and WSS clients independently verified the CA and address. The browser test port was 18081. The normal launcher uses 8000. For remote operation the explicit -WebHost 192.168.137.1 flag binds the listener to the hotspot interface. Trust and login are required there too.

To rerun tests/console_checks.py from a provisioned project, use the existing .local/qa Playwright installation with Chrome and .local/web-pin.txt. Stop the gateway first. The --hardware option operates both boards and writes new screenshots, so preserve prior evidence before repeating it. The 10 Hz and 50 Hz checks are separate from the original campaign.
