# Changelog — Win2Prox

## 1.0.0

### Cambiado
- Interfaz rediseñada por completo: cabecera con logo y asistente de pasos 1→2→3, panel de Actividad (estado, progreso y registro), tarjetas con iconos Fluent de Windows 11, tipografía Segoe UI Variable, interruptores y modo de copia en baldosas.
- Mensajes de tareas en lenguaje natural («Buscando los discos de este PC…» en vez de «Trabajando: do_scan»).
- Etiquetas del paso 2 aclaradas: «Token de API · ID / secreto» y «Código doble factor SSH».
- Paso 2: se quita «Tipo de cuenta» (siempre `pam`); quedan Usuario | Puerto y Contraseña | Código doble factor.

### Añadido
- Botón «Salir» en la cabecera (rojo al pasar el ratón; pide confirmación si hay una tarea en curso).
- Directo SSH: reintento automático (3) de lecturas fallidas y diagnóstico con el código real de Windows (sector dañado, sombra VSS borrada o bloqueo por antivirus).

### Corregido
- Directo SSH: fallo `[Errno 13] Permission denied` a mitad de copia. Windows borraba la sombra VSS al llenarse el espacio de instantáneas (evento Volsnap 33) si escribía en C: durante la copia (p. ej. Windows Update). Ahora se amplía temporalmente ese máximo (usado + 60 % del libre) y se restaura al terminar.
- Directo SSH: si la copia o la importación fallan, se borra el temporal del nodo Proxmox (antes quedaba ocupando espacio).
- Directo SSH: las sombras VSS ya no quedan huérfanas si falla la conexión SSH o la preparación del disco.
- Directo SSH: el emisor verifica que el nodo confirma exactamente los bytes enviados (`RECV-OK n` = enviados); si no, aborta y borra el temporal.
- Los desplegables vacíos ya no muestran el texto «CTkComboBox», así que almacén, red y temporal se preseleccionan al conectar.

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