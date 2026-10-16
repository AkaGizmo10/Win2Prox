# AGENTES.md — Reglas de trabajo en este repo (Win2Prox)

## Build y unificado del exe (OBLIGATORIO)

1. **Antes de compilar, comprobar si la app está abierta:**
   `Get-Process Win2Prox, ProxVirt -ErrorAction SilentlyContinue`
2. **Si está ABIERTA: NO compilar todavía. Pedir al usuario que la cierre**
   y esperar confirmación. Compilar a staging con la app abierta es trabajo
   perdido (luego hay que unificar igual).
3. **Si está CERRADA (caso habitual): compilar DIRECTO a `dist\`:**
   `pyinstaller ... --distpath dist --workpath build ...`
   Sin staging ni unificado posterior. Al terminar, listar `dist\`.
4. **PROHIBIDO encadenar copia o limpieza en el mismo comando del build.**
   Nada de `Copy-Item ...; Remove-Item dist_new` seguido: si la copia falla
   (exe bloqueado), la limpieza **borra el build nuevo** y hay que
   recompilar ~4 min. Ya pasó tres veces.
5. **Unificar (solo caso staging) en paso separado y en este orden:**
   a) comprobar proceso cerrado (punto 1);
   b) `Copy-Item dist_new\<exe> dist\ -Force -ErrorAction Stop`;
   c) solo si (b) sale COPY-OK: borrar `build_new, dist_new` y el exe viejo
      si hubo renombre, y listar `dist\` para confirmar **versión única**.
5. El exe lleva siempre: `--onefile --windowed --uac-admin`,
   `--icon assets\logo.ico`, `--add-data "assets;assets"`,
   `--version-file version_info.txt`.
   Tras cambiar el `.ico`, el usuario debe desanclar/re-anclar la barra
   (Windows cachea iconos).

## App

- Un solo `dist\<Nombre>.exe`. Nada de exes duplicados ni `dist_new` colgado.
- La app corre **elevada** (admin): VSS, FSCTL de volumen y `\\.\C:` lo exigen.
- Sin ventanas negras: todo PowerShell/exe via `winutil.py` (hidden + SW_HIDE).
- Disco siempre `qcow2`. VM: controladora `lsi` (LSI 53C895A de Proxmox),
  disco en `sata0`, arranque `sata0;net0` (arranca sin drivers VirtIO).
- `_toggle_show`, OTP web y OTP SSH son códigos distintos (no mezclar).
- Log en `%USERPROFILE%\.win2prox\win2prox.log`.
