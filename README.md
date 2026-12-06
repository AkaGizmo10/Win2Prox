# Win2Prox — P2V en caliente Windows físico → Proxmox VE (siempre qcow2)

App de escritorio Windows que:
1. **Captura el disco en caliente DIRECTO a qcow2** con VSS (sin VHDX intermedio): shadow por volumen + RAW sparse temporal (se borra solo) + `qemu-img convert -O qcow2`. Eliges el **disco físico** completo.
3. **Pide credenciales Proxmox** (host, puerto API, usuario@realm, password) y **crea la VM** con los parámetros que elijas: CPU (sockets/cores), RAM, nombre, VMID, nodo, storage, bridge, BIOS (SeaBIOS/OVMF), máquina (q35/i440fx), red (virtio/e1000), TPM, EFI, arranque.
4. **Sube el qcow2 por SSH + `qm importdisk --format qcow2`** y lo adjunta como `scsi0` (virtio-scsi). Funciona con directory/NFS (qcow2 nativo) y también con LVM-thin/ZFS/Ceph (Proxmox convierte solo).

## Requisitos
- Windows 10/11 físico, **ejecutar como Administrador**.
- Python 3.11+ si corres desde fuente.
- Proxmox VE 7/8.x accesible (API 8006 + SSH 22). Usuario con permiso `VM.Allocate, Datastore.AllocateSpace` — lo más simple: `root@pam` (misma password vale para API y SSH, que es lo que usa `qm`).

## Uso rápido (fuente)
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python src\main.py
```

Flujo en la app:
- Paso 1 (opcional): Escanear discos → exportar DIRECTO a qcow2 local.
- Paso 2: host, puerto 8006, root/pam, password (+OTP si hay 2FA) → Conectar.
- Paso 3: elige nodo/storage/bridge/CPU/RAM/BIOS/etc + disco origen.
  - **Streaming (defecto, sin guardar nada local)**: VSS → RAW sparse por SFTP a /tmp en Proxmox (ceros no se envían) → `qm importdisk --format qcow2` convierte allí → scsi0.
  - Clásico: desmarca streaming y sube el qcow2 del paso 1.
- Paso 2: host, puerto 8006, root, pam, password → Conectar.
- Paso 3: elige nodo/storage/bridge/CPU/RAM/BIOS/etc → Crear VM + subir qcow2.

## Instalador .exe
```powershell
pip install pyinstaller
.\build.ps1
# genera dist\Win2Prox.exe
# (opcional) compila installer.iss con Inno Setup para un Setup-Win2Prox.exe
```

## Publicar una versión (GitHub Actions)
El workflow `.github/workflows/release.yml` compila `Win2Prox.exe` y el instalador en Windows y los publica en la **Release** del repositorio (con `SHA256SUMS.txt`).

```powershell
git tag v1.0.0
git push origin v1.0.0
```

- El tag `vX.Y.Z` fija la versión en `version_info.txt`, `installer.iss` y `src/proxvirt/__init__.py` durante la compilación (no se commitea).
- También se puede lanzar a mano desde **Actions → Release Windows EXE → Run workflow** (en ese caso solo genera el artefacto, sin Release).
- El instalador `Setup-Win2Prox.exe` se incluye si Inno Setup está disponible en el runner.

`qemu-img.exe` se descarga solo al primer uso en `%USERPROFILE%\.win2prox\tools`.
- qemu-img Windows: build Cloudbase (se descarga el zip automáticamente).

## Notas técnicas
- La API de Proxmox `/upload` NO acepta qcow2 arbitrarios → por eso se sube por SFTP a `/tmp` y se importa con `qm importdisk`.
- Si el firmware local es UEFI se sugiere `ovmf+q35+efidisk`; si Legacy, `seabios`.
- Post-migración: instala [VirtIO drivers](https://pve.proxmox.com/wiki/Windows_VirtIO_Drivers) + QEMU Guest Agent, verifica orden de arranque y reactiva Windows/Office.

## Seguridad
- No se guardan passwords en disco (solo memoria).
- Para SSL autofirmado desmarca "Verificar SSL" (habitual en Proxmox).
