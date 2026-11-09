# Changelog — Win2Prox

## 0.1.0

### Añadido
- Migración P2V en caliente Windows físico → Proxmox VE, siempre qcow2.
- Captura directa sin VHDX: VSS por volumen + RAW sparse temporal + `qemu-img -O qcow2`.
- Modo Directo SSH: framing `[offset:u64][size:u32][datos]` + `ENDMAGIC`, receptor `python3 + os.pwrite`, una sola conexión SSH (compatible con MFA).
- VM: controladora `lsi`, disco `sata0`, arranque `sata0;net0`.
- Multi-disco: casillas ordenables en paso 1.
- Bitmap NTFS (`$Bitmap`) para leer solo lo ocupado.
- VSS robusto: arranque servicios, diagnóstico, auto-reparación, reintento.
- ETA en transferencia, monitor de conversión qcow2 (parsea `%` de stderr).
- Barra de progreso lenta suave.
- CPU dinámica desde API Proxmox (`/capabilities/qemu/cpu`), modelos de red completos, selector de controladora de disco.
- Metadatos de versión en el exe (Teknoservice S.L. → Win2Prox).
- Icono `logo.ico` con 10 tamaños.

### Cambiado
- Renombre completo ProxVirt → Win2Prox (título, sidebar, log, temporales, build, installer, README, docs).
- NBD eliminado (`nbdserve.py`, `nbd_migrate.py`).
- Copyright del exe: Win2Prox.
- Lista de CPU ordenada por categorías (host, genéricas, Intel, AMD) en ttk.Combobox compacto y oscuro.

### Corregido
- `SeManageVolumePrivilege` (fix `argtypes` truncación handles 32-bit → WinError 6).
- `_parse_bitmap` fix `gap_lcn = max(0, ...)`.
- Cola fantasma bitmap: recorte por `fs_size` + tolerancia EOF en últimos 8 MB (`TAIL_PAD`).
- Recorte FS en vía FSCTL.
- `_move_disk` por identidad, `_refresh_src_label` en vivo.