# Seguridad

## Modelo de amenazas

El orquestador ejecuta como root en la Raspberry Pi y tiene acceso SSH a servidores de produccion con JetBackup5. El modelo de seguridad minimiza el impacto si la Pi es comprometida.

## Capas de proteccion

### 1. Clave SSH con restriccion de comando

La clave SSH de la Pi esta restringida en cada servidor mediante `command=` en authorized_keys:

```
command="/usr/local/bin/jetbackup-ssh-gate.sh",no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty ssh-ed25519 AAAA...
```

Esto significa que incluso si un atacante obtiene la clave privada de la Pi:

- **No puede abrir shell** en los servidores
- **No puede ejecutar comandos arbitrarios**
- **No puede crear tuneles** ni reenviar puertos
- **Solo puede ejecutar** funciones de la API JetBackup5 autorizadas

**Prerequisito: el servidor no acepta entorno controlado por el cliente.** Esta
capa (y el gate de la siguiente) solo protegen mientras sshd no acepte variables
de entorno del cliente: `PermitUserEnvironment no` (default) y un `AcceptEnv` que
no incluya `BASH_ENV` ni similares (el default de OpenSSH no los acepta; el
`AcceptEnv LANG LC_*` de Debian/Ubuntu tampoco los cubre). Medido en local
(2026-12-15): con `BASH_ENV` aceptado, bash no interactivo lo lee **antes** de
ejecutar el comando forzado, es decir, antes del gate — el codigo inyectado corre
en el shell del usuario sin pasar por ninguna validacion. El gate no puede
mitigar ese vector; la mitigacion es de configuracion de sshd. Verificar con:

```bash
# En cada servidor (esperado: PermitUserEnvironment no, sin BASH_ENV en AcceptEnv)
sshd -T | grep -E 'acceptenv|permituserenvironment'
```

### 2. Gate script con whitelist

El script `jetbackup-ssh-gate.sh` acepta solo dos formas de comando, y las valida
**contra la cadena completa**, anclada por ambos extremos (nunca por prefijo ni
por subcadena):

```
echo "jetbackup-remote-ok"
jetbackup5api -F <funcion autorizada> [-D "<k=v&k2=v2>"] [-O json]
```

La lista es la retenida en `3d6270a` (`getBackupJob`,
`runBackupJobManually`, `manageBackupJob`, `listBackupJobs`,
`manageDestinationState`, `getDestination`, `listDestinations`,
`listQueueGroups`, `getQueueGroup`, `listQueueItems`, `stopQueueGroup`,
`clearQueue`, `listLogs`, `getLog`, `listLogItems`, `getLogItem`). Todos los
call sites estan en `src/jetbackup_remote/jetbackup_api.py`; `listDestinations`
no lo invoca el orquestador pero se conserva como funcion de diagnostico
autorizada.

**El whitelist restringe funciones, no parametros.** La validacion de `-D`
acepta cualquier pareja `clave=valor` dentro del juego de caracteres, para
cualquier funcion de la lista. Si JetBackup soportara una accion destructiva
dentro de una funcion autorizada, esa accion pasaria el gate; el contrato del
gate es de forma, no de semantica. En la practica (doc oficial v5.4,
https://docs.jetbackup.com/v5.4/api/BackupJobs/manageBackupJob.html), las
acciones destructivas son funciones aparte fuera de la lista (`deleteBackupJob`,
`deleteDestination`, `deleteSnapshot`): `manageBackupJob` solo admite
`action=create|modify`, y el borrado no viaja como parametro.

`-D` se valida como **pares `clave=valor` unidos por `&`**: una o mas parejas,
con claves y valores limitados a `A-Za-z0-9_.-` y el `&` como unico separador.
Eso deja fuera los metacaracteres de shell (`;`, `|`, `&&`, `$( )`, backticks,
saltos de linea, espacios), un `=` extra dentro de un valor, y cualquier
contenido de `-D` que no sea una pareja: un `-D "--"`, que la CLI de JetBackup
leeria como una opcion, no pasa la validacion. El valor de una pareja si puede
empezar por `-` (`k=-v`): viaja dentro del argumento `-D` ya entrecomillado, no
como opcion.

Los identificadores que el orquestador envia (`job_id` de config, `_id` de
queue group, log y log item) son ObjectIds hexadecimales o identificadores
alfanumericos cortos, cubiertos por ese juego de caracteres. Un id fuera de el
se **rechaza por diseño** (fail-closed): el gate no intenta adivinar. Desde la
v0.3.2, `job_id` y `destination_id` se validan ademas **al cargar la
configuracion** (`_require_gate_charset` en `config.py`): un error tipografico
falla en `jetbackup-remote validate`, no a las 00:01 en produccion. Los `_id`
que devuelve la API no pueden prevalidarse: siguen fail-closed en el gate.

Tras validar, el gate reconstruye el argv y hace `exec` directo: **la cadena no
se vuelve a interpretar por una shell**, asi que no hay sustitucion de comandos
ni comandos encadenados posibles.

Todo lo demas es **DENIED** y registrado via syslog.

El registro es **informativo, nunca parte de la decision**: si `logger` no esta
en el `PATH` del usuario de la clave, el gate deniega y permite igual, y las
lineas de log se pierden. `jetbackup5api` si debe estar en el `PATH` del usuario
o la llamada autorizada fallara con `127`. La sonda de conectividad, en cambio,
no depende de nada externo: responde con el `printf` del propio shell.

### 3. Opciones SSH deshabilitadas

- `no-port-forwarding`: impide tuneles SSH
- `no-X11-forwarding`: impide forwarding X11
- `no-agent-forwarding`: impide reutilizar el agente SSH
- `no-pty`: impide obtener terminal interactiva

### 4. Systemd hardening

El servicio systemd usa:

- `ProtectSystem=strict`: sistema de ficheros solo lectura excepto paths autorizados
- `PrivateTmp=true`: /tmp aislado
- `NoNewPrivileges=true`: sin escalada de privilegios
- `ProtectHome=true`: /home inaccesible
- `ProtectKernelModules=true`: no puede cargar modulos
- `ProtectKernelTunables=true`: no puede modificar sysctl

## Auditoria

### Verificar gate en servidores

```bash
# Intentar comando no autorizado desde la Pi
ssh -i /root/.ssh/id_ed25519 -p 51514 root@servidor "ls /"
# Esperado: "ERROR: Command not allowed: ls /"

# Intentar los casos del informe de disclosure AID-2739 (prefijo valido + metacaracter)
ssh -i /root/.ssh/id_ed25519 -p 51514 root@servidor 'jetbackup5api -F listBackupJobs; id'
ssh -i /root/.ssh/id_ed25519 -p 51514 root@servidor 'echo $(id -un)'
# Esperado: "ERROR: Command not allowed" en ambos (nada se ejecuta)

# Verificar en syslog del servidor
journalctl -t jetbackup-ssh-gate | tail -5
```

### Verificar restricciones authorized_keys

```bash
# En cada servidor
grep "jetbackup-ssh-gate" /root/.ssh/authorized_keys
# Verificar que tiene command=, no-port-forwarding, etc.
```

## Rotacion de claves

Si se sospecha compromiso de la clave SSH:

```bash
# 1. En la Pi, generar nueva clave
ssh-keygen -t ed25519 -f /root/.ssh/id_ed25519_new -N ""

# 2. En cada servidor, reemplazar la clave publica vieja
# (usar acceso alternativo, no la clave comprometida)

# 3. Verificar acceso con la nueva clave
jetbackup-remote test

# 4. Eliminar la clave vieja
rm /root/.ssh/id_ed25519_old*
```

## Buenas practicas

- **No almacenar credenciales SMTP** en el config.json si el servidor de correo acepta relay sin autenticacion (localhost:25)
- **Limitar IPs** en el firewall de los servidores: solo la IP de la Pi deberia poder conectar por SSH con esta clave
- **Monitorizar los logs** del gate: un DENIED inesperado puede indicar intento de acceso no autorizado
- **Revisar periodicamente** los authorized_keys de los servidores para asegurar que las restricciones siguen activas
