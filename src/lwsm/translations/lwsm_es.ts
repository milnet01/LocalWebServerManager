<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE TS>
<TS version="2.1" language="es" sourcelanguage="en">
<context>
    <name>ActionsDialog</name>
    <message>
        <source>Custom actions for %1</source>
        <translation>Acciones personalizadas de %1</translation>
    </message>
    <message>
        <source>Custom actions</source>
        <translation>Acciones personalizadas</translation>
    </message>
    <message>
        <source>&amp;Add…</source>
        <translation>&amp;Añadir…</translation>
    </message>
    <message>
        <source>&amp;Edit…</source>
        <translation>&amp;Editar…</translation>
    </message>
    <message>
        <source>&amp;Remove</source>
        <translation>&amp;Quitar</translation>
    </message>
    <message>
        <source>Move &amp;up</source>
        <translation>&amp;Subir</translation>
    </message>
    <message>
        <source>Move &amp;down</source>
        <translation>&amp;Bajar</translation>
    </message>
    <message>
        <source>Not usable: %1</source>
        <translation>No se puede usar: %1</translation>
    </message>
    <message>
        <source>Opens %1</source>
        <translation>Abre %1</translation>
    </message>
    <message>
        <source>Opens %1 on the project&apos;s port</source>
        <translation>Abre %1 en el puerto del proyecto</translation>
    </message>
    <message>
        <source>Runs: %1</source>
        <translation>Ejecuta: %1</translation>
    </message>
    <message>
        <source>Edit action</source>
        <translation>Editar acción</translation>
    </message>
    <message>
        <source>Add action</source>
        <translation>Añadir acción</translation>
    </message>
    <message>
        <source>&amp;Label</source>
        <translation>E&amp;tiqueta</translation>
    </message>
    <message>
        <source>&amp;What it does</source>
        <translation>Qué &amp;hace</translation>
    </message>
    <message>
        <source>&amp;File</source>
        <translation>Arch&amp;ivo</translation>
    </message>
    <message>
        <source>&amp;Browse…</source>
        <translation>E&amp;xaminar…</translation>
    </message>
    <message>
        <source>Web &amp;address</source>
        <translation>&amp;Dirección web</translation>
    </message>
    <message>
        <source>Use the project&apos;s &amp;port</source>
        <translation>Usar el &amp;puerto del proyecto</translation>
    </message>
    <message>
        <source>Co&amp;mmand</source>
        <translation>C&amp;omando</translation>
    </message>
    <message>
        <source>Open a file</source>
        <translation>Abrir un archivo</translation>
    </message>
    <message>
        <source>Open a web page</source>
        <translation>Abrir una página web</translation>
    </message>
    <message>
        <source>Run a command</source>
        <translation>Ejecutar un comando</translation>
    </message>
    <message>
        <source>Only when the project is &amp;running</source>
        <translation>Solo con el proyecto en &amp;marcha</translation>
    </message>
    <message>
        <source>Choose a file</source>
        <translation>Elegir un archivo</translation>
    </message>
    <message>
        <source>The command cannot be read: %1</source>
        <translation>No se puede leer el comando: %1</translation>
    </message>
    <message>
        <source>Not saved: %1</source>
        <translation>No se guardó: %1</translation>
    </message>
</context>
<context>
    <name>Core</name>
    <message numerus="yes">
        <source>more than %1 actions; only the first are used</source>
        <translation>
            <numerusform>hay más de %1 acción; solo se usa la primera</numerusform>
            <numerusform>hay más de %1 acciones; solo se usan las primeras</numerusform>
        </translation>
    </message>
    <message>
        <source>not valid JSON</source>
        <translation>no es JSON válido</translation>
    </message>
    <message>
        <source>not a JSON object</source>
        <translation>no es un objeto JSON</translation>
    </message>
    <message>
        <source>kind %1 is not one of %2</source>
        <translation>kind %1 no es uno de %2</translation>
    </message>
    <message numerus="yes">
        <source>argv must be a list of 1 to %1 strings</source>
        <translation>
            <numerusform>argv debe ser una lista de una sola cadena</numerusform>
            <numerusform>argv debe ser una lista de 1 a %1 cadenas</numerusform>
        </translation>
    </message>
    <message>
        <source>an argv element</source>
        <translation>un elemento de argv</translation>
    </message>
    <message>
        <source>label is missing or not text</source>
        <translation>falta label o no es texto</translation>
    </message>
    <message numerus="yes">
        <source>label must be 1 to %1 characters</source>
        <translation>
            <numerusform>label debe tener %1 carácter</numerusform>
            <numerusform>label debe tener entre 1 y %1 caracteres</numerusform>
        </translation>
    </message>
    <message>
        <source>label holds a control or format character</source>
        <translation>label contiene un carácter de control o de formato</translation>
    </message>
    <message numerus="yes">
        <source>%1 must be text of 1 to %2 characters</source>
        <translation>
            <numerusform>%1 debe ser un texto de %2 carácter</numerusform>
            <numerusform>%1 debe ser un texto de 1 a %2 caracteres</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 holds a NUL character</source>
        <translation>%1 contiene un carácter NUL</translation>
    </message>
    <message>
        <source>%1 must be true or false</source>
        <translation>%1 debe ser true o false</translation>
    </message>
    <message>
        <source>url is not a valid web address</source>
        <translation>url no es una dirección web válida</translation>
    </message>
    <message>
        <source>url must start with http:// or https://</source>
        <translation>url debe empezar por http:// o https://</translation>
    </message>
    <message>
        <source>url names no host</source>
        <translation>url no indica ningún servidor</translation>
    </message>
    <message>
        <source>url carries a user name or password</source>
        <translation>url incluye un nombre de usuario o una contraseña</translation>
    </message>
    <message>
        <source>url names a port, and the project&apos;s port was asked for</source>
        <translation>url indica un puerto, pero se pidió usar el del proyecto</translation>
    </message>
    <message>
        <source>the project has no port to open the page on</source>
        <translation>el proyecto no tiene puerto en el que abrir la página</translation>
    </message>
    <message>
        <source>%1 did not answer in time</source>
        <translation>%1 no respondió a tiempo</translation>
    </message>
    <message>
        <source>%1 does not exist</source>
        <translation>%1 no existe</translation>
    </message>
    <message>
        <source>%1 is outside the project</source>
        <translation>%1 está fuera del proyecto</translation>
    </message>
    <message>
        <source>%1 cannot be read (%2)</source>
        <translation>%1 no se puede leer (%2)</translation>
    </message>
    <message>
        <source>%1 is neither a folder nor a regular file</source>
        <translation>%1 no es una carpeta ni un archivo normal</translation>
    </message>
    <message>
        <source>%1 is a desktop entry, which opening would run</source>
        <translation>%1 es una entrada de escritorio, y abrirlo lo ejecutaría</translation>
    </message>
    <message>
        <source>%1 is executable, which opening could run</source>
        <translation>%1 es ejecutable, y abrirlo podría ejecutarlo</translation>
    </message>
    <message>
        <source>%1 is unreadable, so a change to it could not re-arm the confirmation</source>
        <translation>%1 no se puede leer, así que si cambiara no se volvería a pedir confirmación</translation>
    </message>
    <message>
        <source>log path is not a regular file</source>
        <translation>la ruta del registro no es un archivo normal</translation>
    </message>
    <message>
        <source>log path has another hard link</source>
        <translation>la ruta del registro tiene otro enlace físico</translation>
    </message>
    <message>
        <source>log path is owned by another user</source>
        <translation>la ruta del registro pertenece a otro usuario</translation>
    </message>
    <message>
        <source>the app&apos;s path is not valid UTF-8, which a login entry cannot name</source>
        <translation>la ruta de la aplicación no es UTF-8 válido, algo que una entrada de inicio de sesión no admite</translation>
    </message>
    <message>
        <source>the app&apos;s path holds a control character, which a login entry cannot name</source>
        <translation>la ruta de la aplicación contiene un carácter de control, que una entrada de inicio de sesión no admite</translation>
    </message>
    <message>
        <source>%1: could not be removed (%2)</source>
        <translation>%1: no se pudo eliminar (%2)</translation>
    </message>
    <message>
        <source>did not answer in time</source>
        <translation>no respondió a tiempo</translation>
    </message>
    <message>
        <source>a file or folder it uses did not answer in time</source>
        <translation>un archivo o una carpeta que usa no respondió a tiempo</translation>
    </message>
    <message>
        <source>its folder did not answer in time</source>
        <translation>su carpeta no respondió a tiempo</translation>
    </message>
    <message>
        <source>refusing to open %1: not an http(s) URL</source>
        <translation>no se abre %1: no es una dirección http(s)</translation>
    </message>
    <message>
        <source>could not launch %1: %2</source>
        <translation>no se pudo abrir %1: %2</translation>
    </message>
    <message>
        <source>%1 holds no Compose file (%2)</source>
        <translation>%1 no contiene ningún archivo de Compose (%2)</translation>
    </message>
    <message>
        <source>its answer is too large to read</source>
        <translation>su respuesta es demasiado grande para leerla</translation>
    </message>
    <message>
        <source>Docker did not answer in a form this app can read</source>
        <translation>Docker respondió en un formato que esta aplicación no puede leer</translation>
    </message>
    <message numerus="yes">
        <source>Docker did not answer within %1 seconds</source>
        <translation>
            <numerusform>Docker no respondió en %1 segundo</numerusform>
            <numerusform>Docker no respondió en %1 segundos</numerusform>
        </translation>
    </message>
    <message>
        <source>Docker did not answer: it is not installed</source>
        <translation>Docker no respondió: no está instalado</translation>
    </message>
    <message>
        <source>Docker did not answer: %1</source>
        <translation>Docker no respondió: %1</translation>
    </message>
    <message>
        <source>Your account may not use Docker. An administrator can add it to the &quot;docker&quot; group; log out and in afterwards. Anyone in that group has full control of this computer.</source>
        <translation>Esta cuenta no tiene permiso para usar Docker. Un administrador puede añadirla al grupo «docker»; después hay que cerrar la sesión y volver a entrar. Quien pertenece a ese grupo tiene control total de este equipo.</translation>
    </message>
    <message>
        <source>Docker is not running. Start it, then try again.</source>
        <translation>Docker no está en marcha. Hay que iniciarlo y volver a intentarlo.</translation>
    </message>
    <message>
        <source>Docker did not answer</source>
        <translation>Docker no respondió</translation>
    </message>
    <message>
        <source>%1 runs in Docker, and Docker is not installed. Install Docker and its Compose plugin, then press Start again. This version cannot use Podman instead.</source>
        <translation>%1 funciona con Docker, y Docker no está instalado. Hay que instalar Docker y su complemento Compose, y luego pulsar Iniciar de nuevo. Esta versión no puede usar Podman en su lugar.</translation>
    </message>
    <message>
        <source>%1 runs in Docker, and Docker is not installed. Install Docker and its Compose plugin, then press Start again.</source>
        <translation>%1 funciona con Docker, y Docker no está instalado. Hay que instalar Docker y su complemento Compose, y luego pulsar Iniciar de nuevo.</translation>
    </message>
    <message>
        <source>Docker is installed, but its Compose plugin is not. Install the plugin; most systems call it docker-compose-plugin, docker-compose-v2 or docker-compose.</source>
        <translation>Docker está instalado, pero falta su complemento Compose. Hay que instalarlo; en la mayoría de los sistemas se llama docker-compose-plugin, docker-compose-v2 o docker-compose.</translation>
    </message>
    <message>
        <source>%1 was not started: Docker already has containers called %2 from another folder, and starting would replace them. Add a line such as name: my-site at the top of this project&apos;s Compose file, or change COMPOSE_PROJECT_NAME if its .env file sets that, or remove the other containers.</source>
        <translation>%1 no se inició: Docker ya tiene contenedores llamados %2 de otra carpeta, e iniciarlo los reemplazaría. Se puede añadir una línea como name: my-site al principio del archivo de Compose de este proyecto, cambiar COMPOSE_PROJECT_NAME si su archivo .env lo define, o eliminar los otros contenedores.</translation>
    </message>
    <message>
        <source>%1 was not started: Docker already has containers called %2 from %3, and starting would replace them. Add a line such as name: my-site at the top of this project&apos;s Compose file, or change COMPOSE_PROJECT_NAME if its .env file sets that, or remove the other containers.</source>
        <translation>%1 no se inició: Docker ya tiene contenedores llamados %2, de la carpeta %3, e iniciarlo los reemplazaría. Se puede añadir una línea como name: my-site al principio del archivo de Compose de este proyecto, cambiar COMPOSE_PROJECT_NAME si su archivo .env lo define, o eliminar los otros contenedores.</translation>
    </message>
    <message numerus="yes">
        <source>Docker Compose did not finish reading %1&apos;s files within %2 seconds</source>
        <translation>
            <numerusform>Docker Compose no terminó de leer los archivos de %1 en %2 segundo</numerusform>
            <numerusform>Docker Compose no terminó de leer los archivos de %1 en %2 segundos</numerusform>
        </translation>
    </message>
    <message>
        <source>Docker Compose cannot read %1&apos;s files. To see why, run docker compose config in its folder.</source>
        <translation>Docker Compose no puede leer los archivos de %1. Para saber por qué, ejecutar docker compose config en su carpeta.</translation>
    </message>
    <message numerus="yes">
        <source>%1 is still stopping: Docker had not finished after %2 seconds</source>
        <translation>
            <numerusform>%1 aún se está deteniendo: Docker no había terminado después de %2 segundo</numerusform>
            <numerusform>%1 aún se está deteniendo: Docker no había terminado después de %2 segundos</numerusform>
        </translation>
    </message>
    <message>
        <source>not a regular file</source>
        <translation>no es un archivo normal</translation>
    </message>
    <message numerus="yes">
        <source>too large: %1 bytes, limit %2</source>
        <translation>
            <numerusform>demasiado grande: %1 bytes, límite %2</numerusform>
            <numerusform>demasiado grande: %1 bytes, límite %2</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>too large: over %1 bytes</source>
        <translation>
            <numerusform>demasiado grande: más de %1 byte</numerusform>
            <numerusform>demasiado grande: más de %1 bytes</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 is not a JSON value</source>
        <translation>%1 no es un valor JSON</translation>
    </message>
    <message>
        <source>%1: cannot be examined (%2)</source>
        <translation>%1: no se puede examinar (%2)</translation>
    </message>
    <message>
        <source>%1: is a symlink; refusing to replace it</source>
        <translation>%1: es un enlace simbólico; no se reemplaza</translation>
    </message>
    <message>
        <source>%1: is not a regular file; refusing to replace it</source>
        <translation>%1: no es un archivo normal; no se reemplaza</translation>
    </message>
    <message numerus="yes">
        <source>%1: too large to write: %2 bytes, limit %3; not written</source>
        <translation>
            <numerusform>%1: demasiado grande para escribirlo: %2 bytes, límite %3; no se escribió</numerusform>
            <numerusform>%1: demasiado grande para escribirlo: %2 bytes, límite %3; no se escribió</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: cannot be created (%2)</source>
        <translation>%1: no se puede crear (%2)</translation>
    </message>
    <message>
        <source>%1: could not be written (%2)</source>
        <translation>%1: no se pudo escribir (%2)</translation>
    </message>
    <message>
        <source>%1: written, but the directory entry could not be made durable (%2)</source>
        <translation>%1: se escribió, pero no se pudo asegurar en el disco su entrada de directorio (%2)</translation>
    </message>
    <message>
        <source>a process that cannot be inspected</source>
        <translation>un proceso que no se puede examinar</translation>
    </message>
    <message>
        <source>process %1, whose program could not be read</source>
        <translation>el proceso %1, cuyo programa no se pudo leer</translation>
    </message>
    <message>
        <source>%1 (PID %2)</source>
        <translation>%1 (PID %2)</translation>
    </message>
    <message>
        <source>%1: %2</source>
        <translation>%1: %2</translation>
    </message>
    <message>
        <source>could not start %1: %2</source>
        <translation>no se pudo iniciar %1: %2</translation>
    </message>
    <message>
        <source>could not restart %1: %2</source>
        <translation>no se pudo reiniciar %1: %2</translation>
    </message>
    <message>
        <source>could not stop %1: %2</source>
        <translation>no se pudo detener %1: %2</translation>
    </message>
    <message>
        <source>%1: port %2 is in use by %3 — free it, or change this project&apos;s port</source>
        <translation>%1: el puerto %2 está en uso por %3; hay que liberarlo o cambiar el puerto de este proyecto</translation>
    </message>
    <message>
        <source>%1: %2 is in use by %3 — free it, or change this project&apos;s socket</source>
        <translation>%1: %2 está en uso por %3; hay que liberarlo o cambiar el socket de este proyecto</translation>
    </message>
    <message>
        <source>%1 was not started: its start command cannot be used, because %2 — change it with Start command… in its menu</source>
        <translation>%1 no se inició: su comando de inicio no se puede usar, porque %2. Se cambia en su menú, con Comando de inicio…</translation>
    </message>
    <message>
        <source>%1 has no launcher recorded — run Rescan first</source>
        <translation>%1 no tiene ningún lanzador registrado; primero hay que pulsar Volver a buscar</translation>
    </message>
    <message>
        <source>the port probe failed: %1: %2</source>
        <translation>falló la comprobación de puertos: %1: %2</translation>
    </message>
    <message>
        <source>a later Stop took its place</source>
        <translation>una orden posterior de Detener ocupó su lugar</translation>
    </message>
    <message>
        <source>could not read %1 to check it belongs to this project</source>
        <translation>no se pudo leer %1 para comprobar que pertenece a este proyecto</translation>
    </message>
    <message>
        <source>the server runs inside %1, whose unit file, folder and command all lie outside this project, so it was left alone</source>
        <translation>el servidor funciona dentro de %1, cuyo archivo de unidad, carpeta y comando están fuera de este proyecto, así que no se tocó</translation>
    </message>
    <message>
        <source>%1 is still in use, so part of the server may still be running</source>
        <translation>%1 sigue en uso, así que parte del servidor puede seguir en marcha</translation>
    </message>
    <message>
        <source>port %1 is still in use, so part of the server may still be running</source>
        <translation>el puerto %1 sigue en uso, así que parte del servidor puede seguir en marcha</translation>
    </message>
    <message numerus="yes">
        <source>process(es) %1 could not be signalled</source>
        <translation>
            <numerusform>no se pudo enviar la señal al proceso %1</numerusform>
            <numerusform>no se pudo enviar la señal a los procesos %1</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>process(es) %1 were still running afterwards</source>
        <translation>
            <numerusform>el proceso %1 seguía en marcha después</numerusform>
            <numerusform>los procesos %1 seguían en marcha después</numerusform>
        </translation>
    </message>
    <message>
        <source>Port status cannot be read right now.</source>
        <translation>Ahora mismo no se puede leer el estado de los puertos.</translation>
    </message>
    <message>
        <source>Port status has not been read yet. Try again in a moment.</source>
        <translation>El estado de los puertos aún no se ha leído. Se puede volver a intentar en un momento.</translation>
    </message>
    <message>
        <source>Nothing is listening on port %1.</source>
        <translation>Nada está escuchando en el puerto %1.</translation>
    </message>
    <message>
        <source>Port %1 is in use on a network address other than localhost, by a process this app does not identify.</source>
        <translation>El puerto %1 está en uso en una dirección de red distinta de localhost, por un proceso que esta aplicación no identifica.</translation>
    </message>
    <message>
        <source>Port %1 is in use by %2, the server of %3.</source>
        <translation>El puerto %1 está en uso por %2, el servidor de %3.</translation>
    </message>
    <message>
        <source>Port %1 is in use by %2.</source>
        <translation>El puerto %1 está en uso por %2.</translation>
    </message>
    <message>
        <source>%1: socket %2 is claimed by %3 — change one of their sockets first</source>
        <translation>%1: el socket %2 ya es de %3; primero hay que cambiar el socket de uno de los dos</translation>
    </message>
    <message>
        <source>%1: port %2 is claimed by %3 — change one of their ports first</source>
        <translation>%1: el puerto %2 ya es de %3; primero hay que cambiar el puerto de uno de los dos</translation>
    </message>
    <message>
        <source>cannot start %1: nothing to start it with</source>
        <translation>no se puede iniciar %1: no hay con qué iniciarlo</translation>
    </message>
    <message>
        <source>%1 %2</source>
        <translation>%1 %2</translation>
    </message>
    <message>
        <source>%1 was not started at login: its launcher is new or has changed — press Start to see it</source>
        <translation>%1 no se inició al abrir la sesión: su lanzador es nuevo o ha cambiado. Para verlo, pulsar Iniciar</translation>
    </message>
    <message>
        <source>cannot stop %1: nothing is supervising it</source>
        <translation>no se puede detener %1: nada lo está supervisando</translation>
    </message>
    <message>
        <source>cannot stop %1: it is no longer listed</source>
        <translation>no se puede detener %1: ya no está en la lista</translation>
    </message>
    <message>
        <source>%1 was not stopped: it changed after Stop all asked</source>
        <translation>%1 no se detuvo: cambió después de la pregunta de Detener todo</translation>
    </message>
    <message>
        <source>cannot run a command for %1</source>
        <translation>no se puede ejecutar un comando para %1</translation>
    </message>
    <message>
        <source>%1: that menu entry is not a command</source>
        <translation>%1: esa entrada del menú no es un comando</translation>
    </message>
    <message>
        <source>%1 is already running a command</source>
        <translation>%1 ya está ejecutando un comando</translation>
    </message>
    <message>
        <source>%1: %2 failed to start: %3</source>
        <translation>%1: no se pudo iniciar %2: %3</translation>
    </message>
    <message>
        <source>no trust store is open, so nothing was withdrawn</source>
        <translation>no hay ningún almacén de confianza abierto, así que no se retiró nada</translation>
    </message>
    <message>
        <source>the socket table cannot be read right now, so the server holding %1&apos;s socket could not be checked again — nothing was done; try again</source>
        <translation>ahora mismo no se puede leer la tabla de sockets, así que no se pudo volver a comprobar el servidor que ocupa el socket de %1. No se hizo nada; se puede volver a intentar</translation>
    </message>
    <message>
        <source>the port table cannot be read right now, so the server holding %1&apos;s port could not be checked again — nothing was done; try again</source>
        <translation>ahora mismo no se puede leer la tabla de puertos, así que no se pudo volver a comprobar el servidor que ocupa el puerto de %1. No se hizo nada; se puede volver a intentar</translation>
    </message>
    <message>
        <source>the server holding %1&apos;s socket changed while you were deciding — nothing was done; try again</source>
        <translation>el servidor que ocupa el socket de %1 cambió mientras se esperaba la respuesta. No se hizo nada; se puede volver a intentar</translation>
    </message>
    <message>
        <source>the server holding %1&apos;s port changed while you were deciding — nothing was done; try again</source>
        <translation>el servidor que ocupa el puerto de %1 cambió mientras se esperaba la respuesta. No se hizo nada; se puede volver a intentar</translation>
    </message>
    <message>
        <source>%1 had already stopped</source>
        <translation>%1 ya se había detenido</translation>
    </message>
    <message>
        <source>%1 was not started by this manager and is not a systemd user service, so it cannot be stopped from here</source>
        <translation>%1 no se inició desde esta aplicación ni es un servicio de usuario de systemd, así que no se puede detener desde aquí</translation>
    </message>
    <message>
        <source>%1 has stopped, but its start command was not run: %2 still listens for its service, so the next connection starts the service again</source>
        <translation>%1 se detuvo, pero no se ejecutó su comando de inicio: %2 sigue escuchando en lugar de su servicio, así que la próxima conexión volverá a iniciar el servicio</translation>
    </message>
    <message>
        <source>%1 has stopped, but %2 still listens for it, so the next connection starts it again</source>
        <translation>%1 se detuvo, pero %2 sigue escuchando en su lugar, así que la próxima conexión lo iniciará de nuevo</translation>
    </message>
    <message>
        <source>%1 did not stay up: its service is failed</source>
        <translation>%1 no se mantuvo en marcha: su servicio ha fallado</translation>
    </message>
    <message>
        <source>%1 did not stay up: its service is inactive</source>
        <translation>%1 no se mantuvo en marcha: su servicio está inactivo</translation>
    </message>
    <message>
        <source>statuses could not be updated: %1</source>
        <translation>no se pudieron actualizar los estados: %1</translation>
    </message>
    <message>
        <source>statuses are updating again</source>
        <translation>los estados se actualizan de nuevo</translation>
    </message>
    <message>
        <source>port status is readable again</source>
        <translation>el estado de los puertos se puede leer de nuevo</translation>
    </message>
    <message>
        <source>it is already being started</source>
        <translation>ya se está iniciando</translation>
    </message>
    <message>
        <source>%1. %2</source>
        <translation>%1. %2</translation>
    </message>
    <message>
        <source>%1 did not stay up: its log says why</source>
        <translation>%1 no se mantuvo en marcha: su registro explica por qué</translation>
    </message>
    <message>
        <source>port status unavailable: %1</source>
        <translation>estado de los puertos no disponible: %1</translation>
    </message>
    <message>
        <source>this manager&apos;s own processes cannot be inspected (%1)</source>
        <translation>no se pueden examinar los procesos de esta aplicación (%1)</translation>
    </message>
    <message>
        <source>its processes cannot be inspected (%1)</source>
        <translation>no se pueden examinar sus procesos (%1)</translation>
    </message>
    <message>
        <source>process %1 is part of the system or of your login session, which this manager never stops</source>
        <translation>el proceso %1 es parte del sistema o de la sesión de usuario, y esta aplicación nunca los detiene</translation>
    </message>
    <message>
        <source>the set includes this manager itself</source>
        <translation>el conjunto incluye a esta misma aplicación</translation>
    </message>
    <message>
        <source>process %1 cannot be inspected (%2)</source>
        <translation>no se puede examinar el proceso %1 (%2)</translation>
    </message>
    <message>
        <source>the server has already stopped</source>
        <translation>el servidor ya se ha detenido</translation>
    </message>
    <message>
        <source>refusing to read %1: not a Compose name</source>
        <translation>no se lee %1: no es un nombre de Compose</translation>
    </message>
    <message>
        <source>the project list could not be read, so its backup was restored; the file that could not be read was kept beside it</source>
        <translation>no se pudo leer la lista de proyectos, así que se restauró su copia de seguridad; el archivo que no se pudo leer se conservó al lado</translation>
    </message>
    <message>
        <source>there is no writable configuration directory</source>
        <translation>no hay ninguna carpeta de configuración en la que se pueda escribir</translation>
    </message>
    <message>
        <source>refusing to overwrite the settings file with defaults: %1</source>
        <translation>no se sobrescribe el archivo de ajustes con los valores predeterminados: %1</translation>
    </message>
    <message>
        <source>The theme you chose could not be used, so %1 is shown.</source>
        <translation>El tema elegido no se pudo usar, así que se muestra %1.</translation>
    </message>
    <message>
        <source>Choose another under Settings &gt; Theme, or import it again.</source>
        <translation>Se puede elegir otro en Ajustes &gt; Tema, o volver a importarlo.</translation>
    </message>
    <message>
        <source>Choose another under Settings &gt; Theme.</source>
        <translation>Se puede elegir otro en Ajustes &gt; Tema.</translation>
    </message>
    <message>
        <source>%1 %2 %3</source>
        <translation>%1 %2 %3</translation>
    </message>
    <message>
        <source>The theme file “%1” is not used: %2</source>
        <translation>El archivo de tema «%1» no se usa: %2</translation>
    </message>
    <message numerus="yes">
        <source>There are %1 theme files, and the app reads only %2. Remove some under Settings &gt; Theme &gt; Remove a theme, then start the app again.</source>
        <translation>
            <numerusform>Hay %1 archivo de tema y la aplicación solo lee %2. Se pueden quitar algunos en Ajustes &gt; Tema &gt; Quitar un tema; después hay que volver a abrir la aplicación.</numerusform>
            <numerusform>Hay %1 archivos de tema y la aplicación solo lee %2. Se pueden quitar algunos en Ajustes &gt; Tema &gt; Quitar un tema; después hay que volver a abrir la aplicación.</numerusform>
        </translation>
    </message>
    <message>
        <source>there is no folder to keep it in</source>
        <translation>no hay ninguna carpeta donde guardarlo</translation>
    </message>
    <message>
        <source>%1 is the project list or its backup. Choose another file.</source>
        <translation>%1 es la lista de proyectos o su copia de seguridad. Hay que elegir otro archivo.</translation>
    </message>
    <message>
        <source>an internal error, recorded in the log</source>
        <translation>error interno, anotado en el registro</translation>
    </message>
    <message>
        <source>a rescan began while the question was open; nothing was imported</source>
        <translation>empezó otra búsqueda de proyectos mientras la pregunta estaba abierta; no se importó nada</translation>
    </message>
    <message>
        <source>[Errno %1] %2</source>
        <translation>[Errno %1] %2</translation>
    </message>
    <message>
        <source>[Errno %1] %2: %3</source>
        <translation>[Errno %1] %2: %3</translation>
    </message>
    <message>
        <source>%1; %2</source>
        <translation>%1; %2</translation>
    </message>
    <message>
        <source>could not read the socket table: %1: %2</source>
        <translation>no se pudo leer la tabla de sockets: %1: %2</translation>
    </message>
    <message numerus="yes">
        <source>not exporting %1 scan folders; a profile holds at most %2</source>
        <translation>
            <numerusform>no se exportan las carpetas de búsqueda (%1); un perfil admite como máximo %2</numerusform>
            <numerusform>no se exportan las carpetas de búsqueda (%1); un perfil admite como máximo %2</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: %2 is not an object</source>
        <translation>%1: %2 no es un objeto</translation>
    </message>
    <message>
        <source>%1: holds keys this version does not carry (%2)</source>
        <translation>%1: contiene claves que esta versión no transfiere (%2)</translation>
    </message>
    <message>
        <source>%1: %2 is not a list of strings</source>
        <translation>%1: %2 no es una lista de cadenas</translation>
    </message>
    <message numerus="yes">
        <source>%1: holds %2 folders, more than %3</source>
        <translation>
            <numerusform>%1: contiene %2 carpetas, más de %3</numerusform>
            <numerusform>%1: contiene %2 carpetas, más de %3</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: %2 is not an absolute path</source>
        <translation>%1: %2 no es una ruta absoluta</translation>
    </message>
    <message>
        <source>the %1 unit</source>
        <extracomment>Where a port number was read, as in &quot;From the site.service unit&quot;.</extracomment>
        <translation>la unidad %1</translation>
    </message>
    <message>
        <source>a quotation mark is not closed</source>
        <translation>hay unas comillas sin cerrar</translation>
    </message>
    <message>
        <source>it ends in a backslash</source>
        <translation>termina en una barra invertida</translation>
    </message>
    <message>
        <source>it cannot be read (%1)</source>
        <translation>no se puede leer (%1)</translation>
    </message>
    <message>
        <source>it is empty</source>
        <translation>está vacío</translation>
    </message>
    <message>
        <source>cannot locate a home directory (%1)</source>
        <translation>no se encuentra la carpeta personal (%1)</translation>
    </message>
    <message>
        <source>%1: %2 %3 is not an integer %4-%5</source>
        <translation>%1: %2 %3 no es un entero de %4 a %5</translation>
    </message>
    <message>
        <source>%1: %2 %3 is not a string</source>
        <translation>%1: %2 %3 no es una cadena</translation>
    </message>
    <message>
        <source>%1: %2 %3 holds an unpaired surrogate</source>
        <translation>%1: %2 %3 contiene un sustituto Unicode suelto</translation>
    </message>
    <message>
        <source>%1: %2 %3 is not true or false</source>
        <translation>%1: %2 %3 no es true ni false</translation>
    </message>
    <message>
        <source>%1: health_path %2 is not a page starting with / and holding only URL path characters</source>
        <translation>%1: health_path %2 no es una página que empiece por / y contenga solo caracteres de ruta de URL</translation>
    </message>
    <message numerus="yes">
        <source>%1: socket_path %2 is not a path starting with / of at most %3 bytes with no control characters</source>
        <translation>
            <numerusform>%1: socket_path %2 no es una ruta que empiece por /, de %3 byte como máximo y sin caracteres de control</numerusform>
            <numerusform>%1: socket_path %2 no es una ruta que empiece por /, de %3 bytes como máximo y sin caracteres de control</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: kind %2 is not a string</source>
        <translation>%1: kind %2 no es una cadena</translation>
    </message>
    <message>
        <source>%1: kind %2 is not one of %3</source>
        <translation>%1: kind %2 no es uno de %3</translation>
    </message>
    <message>
        <source>%1: argv %2 is not a list of strings</source>
        <translation>%1: argv %2 no es una lista de cadenas</translation>
    </message>
    <message>
        <source>%1: argv %2 holds an unpaired surrogate</source>
        <translation>%1: argv %2 contiene un sustituto Unicode suelto</translation>
    </message>
    <message>
        <source>%1: actions %2 is not a list</source>
        <translation>%1: actions %2 no es una lista</translation>
    </message>
    <message>
        <source>%1: actions %2 could not be re-serialised</source>
        <translation>%1: actions %2 no se pudo volver a serializar</translation>
    </message>
    <message>
        <source>is not an object holding exactly port, rule and source</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from is not an object holding exactly port, rule and source&quot;.</extracomment>
        <translation>no es un objeto que contenga exactamente port, rule y source</translation>
    </message>
    <message>
        <source>port %1 is not an integer %2-%3</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from port 0 is not an integer 1-65535&quot;.</extracomment>
        <translation>tiene un port %1 que no es un entero de %2 a %3</translation>
    </message>
    <message>
        <source>rule %1 is not a known rule</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from rule &apos;x&apos; is not a known rule&quot;.</extracomment>
        <translation>tiene un rule %1 que no es una regla conocida</translation>
    </message>
    <message numerus="yes">
        <source>source %1 is not text of 1-%2 characters</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from source &apos;&apos; is not text of 1-120 characters&quot;.</extracomment>
        <translation>
            <numerusform>tiene un source %1 que no es un texto de %2 carácter</numerusform>
            <numerusform>tiene un source %1 que no es un texto de 1 a %2 caracteres</numerusform>
        </translation>
    </message>
    <message>
        <source>names port %1, not the stored port</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from names port 8000, not the stored port&quot;.</extracomment>
        <translation>indica el puerto %1, que no es el guardado</translation>
    </message>
    <message>
        <source>%1: port_from %2</source>
        <extracomment>%1 is a project&apos;s name, and %2 a sentence without its start, such as &quot;names port 8000, not the stored port&quot;. port_from is the name of a field in a file: leave it as it is.</extracomment>
        <translation>%1: port_from %2</translation>
    </message>
    <message>
        <source>%1: port_conflicts is not an array</source>
        <translation>%1: port_conflicts no es una lista</translation>
    </message>
    <message numerus="yes">
        <source>%1: port_conflicts holds more than %2 entries</source>
        <translation>
            <numerusform>%1: port_conflicts contiene más de %2 entrada</numerusform>
            <numerusform>%1: port_conflicts contiene más de %2 entradas</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: port_conflicts is set without port_from</source>
        <translation>%1: port_conflicts está definido sin port_from</translation>
    </message>
    <message>
        <source>%1: port_conflicts entry %2</source>
        <extracomment>%1 is a project&apos;s name, and %2 a sentence without its start, such as &quot;rule &apos;x&apos; is not a known rule&quot;. port_conflicts is the name of a field in a file: leave it as it is.</extracomment>
        <translation>%1: una entrada de port_conflicts %2</translation>
    </message>
    <message>
        <source>%1: port_conflicts repeats the stored port</source>
        <translation>%1: port_conflicts repite el puerto guardado</translation>
    </message>
    <message>
        <source>%1: unrecognised keys could not be kept (%2)</source>
        <translation>%1: no se pudieron conservar las claves no reconocidas (%2)</translation>
    </message>
    <message>
        <source>%1: added %2 is not an RFC 3339 instant</source>
        <translation>%1: added %2 no es una fecha y hora RFC 3339</translation>
    </message>
    <message>
        <source>%1: added %2 has no time-zone offset, so it denotes no instant</source>
        <translation>%1: added %2 no indica la zona horaria, así que no señala ningún instante</translation>
    </message>
    <message>
        <source>%1: cannot be read (%2)</source>
        <translation>%1: no se puede leer (%2)</translation>
    </message>
    <message>
        <source>%1: not valid UTF-8 (%2)</source>
        <translation>%1: no es UTF-8 válido (%2)</translation>
    </message>
    <message>
        <source>%1: not valid JSON (%2)</source>
        <translation>%1: no es JSON válido (%2)</translation>
    </message>
    <message>
        <source>%1: top level is %2, not an object</source>
        <translation>%1: el nivel superior es %2, no un objeto</translation>
    </message>
    <message>
        <source>%1: cannot be parsed (%2: %3)</source>
        <translation>%1: no se puede interpretar (%2: %3)</translation>
    </message>
    <message>
        <source>%1: does not exist yet</source>
        <translation>%1: aún no existe</translation>
    </message>
    <message>
        <source>%1: schema_version %2 is not %3; it was written by a newer version of this app, so it is left alone</source>
        <translation>%1: schema_version %2 no es %3; lo escribió una versión más nueva de esta aplicación, así que no se toca</translation>
    </message>
    <message>
        <source>%1: schema_version %2 is not %3; refusing to guess at its contents</source>
        <translation>%1: schema_version %2 no es %3; no se intenta adivinar su contenido</translation>
    </message>
    <message>
        <source>%1: &apos;projects&apos; is %2, not a list</source>
        <translation>%1: &apos;projects&apos; es %2, no una lista</translation>
    </message>
    <message numerus="yes">
        <source>and %1 more problem(s) in this file, not shown</source>
        <translation>
            <numerusform>y %1 problema más en este archivo, que no se muestra</numerusform>
            <numerusform>y %1 problemas más en este archivo, que no se muestran</numerusform>
        </translation>
    </message>
    <message>
        <source>unrecognised top-level keys could not be kept (%1)</source>
        <translation>no se pudieron conservar las claves no reconocidas del nivel superior (%1)</translation>
    </message>
    <message numerus="yes">
        <source>%1 project(s) past the first %2 were not loaded</source>
        <translation>
            <numerusform>no se cargó %1 proyecto que pasaba del límite de %2</numerusform>
            <numerusform>no se cargaron %1 proyectos que pasaban del límite de %2</numerusform>
        </translation>
    </message>
    <message>
        <source>&quot;projects&quot; is in the file twice; only the last list was read</source>
        <translation>&quot;projects&quot; aparece dos veces en el archivo; solo se leyó la última lista</translation>
    </message>
    <message>
        <source>duplicate key %1; the last value was used</source>
        <translation>clave repetida %1; se usó el último valor</translation>
    </message>
    <message>
        <source>projects[%1]: not an object, skipped</source>
        <translation>projects[%1]: no es un objeto; se omitió</translation>
    </message>
    <message>
        <source>projects[%1]: &apos;name&apos; must be a non-empty string</source>
        <translation>projects[%1]: &apos;name&apos; debe ser una cadena no vacía</translation>
    </message>
    <message>
        <source>projects[%1]: &apos;name&apos; holds an unpaired surrogate</source>
        <translation>projects[%1]: &apos;name&apos; contiene un sustituto Unicode suelto</translation>
    </message>
    <message>
        <source>%1: &apos;path&apos; must be a non-empty string</source>
        <translation>%1: &apos;path&apos; debe ser una cadena no vacía</translation>
    </message>
    <message>
        <source>%1: path %2 holds an unpaired surrogate</source>
        <translation>%1: la ruta %2 contiene un sustituto Unicode suelto</translation>
    </message>
    <message>
        <source>%1: path %2 contains a NUL byte</source>
        <translation>%1: la ruta %2 contiene un byte NUL</translation>
    </message>
    <message>
        <source>%1: path %2 is not absolute</source>
        <translation>%1: la ruta %2 no es absoluta</translation>
    </message>
    <message>
        <source>%1: path %2 must not begin with &apos;//&apos;</source>
        <translation>%1: la ruta %2 no debe empezar por &apos;//&apos;</translation>
    </message>
    <message>
        <source>%1: path %2 must not contain &apos;..&apos;</source>
        <translation>%1: la ruta %2 no debe contener &apos;..&apos;</translation>
    </message>
    <message>
        <source>%1: path %2 is already registered</source>
        <translation>%1: la ruta %2 ya está registrada</translation>
    </message>
    <message numerus="yes">
        <source>%1 records, over the %2 limit</source>
        <translation>
            <numerusform>%1 registro, por encima del límite de %2</numerusform>
            <numerusform>%1 registros, por encima del límite de %2</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: cannot be serialised (%2: %3)</source>
        <translation>%1: no se puede serializar (%2: %3)</translation>
    </message>
    <message numerus="yes">
        <source>%1: would be %2 bytes, over the %3 limit; not written</source>
        <translation>
            <numerusform>%1: ocuparía %2 bytes, más del límite de %3; no se escribió</numerusform>
            <numerusform>%1: ocuparía %2 bytes, más del límite de %3; no se escribió</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: not writing over a registry that could not be loaded (%2)</source>
        <translation>%1: no se sobrescribe una lista de proyectos que no se pudo cargar (%2)</translation>
    </message>
    <message>
        <source>%1: not writing; the load that would license it was read from %2</source>
        <translation>%1: no se escribe; la carga que lo permitiría se leyó de %2</translation>
    </message>
    <message numerus="yes">
        <source>%1: not writing; %2 row(s) were refused at load and would be deleted by a write</source>
        <translation>
            <numerusform>%1: no se escribe; se rechazó %2 fila al cargar y escribir la borraría</numerusform>
            <numerusform>%1: no se escribe; se rechazaron %2 filas al cargar y escribir las borraría</numerusform>
        </translation>
    </message>
    <message>
        <source>the list was changed outside the app since it was read; that version is kept as %1</source>
        <translation>la lista se cambió fuera de la aplicación después de leerla; esa versión se conserva como %1</translation>
    </message>
    <message>
        <source>%1: not writing; could not check whether it was changed outside the app (%2)</source>
        <translation>%1: no se escribe; no se pudo comprobar si se cambió fuera de la aplicación (%2)</translation>
    </message>
    <message>
        <source>%1: not writing; it was changed outside the app and that version could not be kept (%2)</source>
        <translation>%1: no se escribe; se cambió fuera de la aplicación y no se pudo conservar esa versión (%2)</translation>
    </message>
    <message>
        <source>%1: not writing; its backup could not be saved (%2)</source>
        <translation>%1: no se escribe; no se pudo guardar su copia de seguridad (%2)</translation>
    </message>
    <message>
        <source>%1: its backup could not be read (%2)</source>
        <translation>%1: no se pudo leer su copia de seguridad (%2)</translation>
    </message>
    <message>
        <source>the damaged file is kept as %1 (%2)</source>
        <translation>el archivo dañado se conserva como %1 (%2)</translation>
    </message>
    <message>
        <source>%1: the backup could not be restored (%2)</source>
        <translation>%1: no se pudo restaurar la copia de seguridad (%2)</translation>
    </message>
    <message>
        <source>the restored list was written, but its safety on disk could not be confirmed</source>
        <translation>la lista restaurada se escribió, pero no se pudo confirmar que esté a salvo en el disco</translation>
    </message>
    <message numerus="yes">
        <source>and %1 more merge note(s), not shown</source>
        <translation>
            <numerusform>y %1 nota más de la combinación, que no se muestra</numerusform>
            <numerusform>y %1 notas más de la combinación, que no se muestran</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: there are no projects to export</source>
        <translation>%1: no hay proyectos que exportar</translation>
    </message>
    <message>
        <source>%1: not exporting a profile from a registry that could not be loaded (%2)</source>
        <translation>%1: no se exporta un perfil a partir de una lista de proyectos que no se pudo cargar (%2)</translation>
    </message>
    <message>
        <source>%1: not exporting over the project list or its backup; choose another file</source>
        <translation>%1: no se exporta encima de la lista de proyectos ni de su copia de seguridad; hay que elegir otro archivo</translation>
    </message>
    <message>
        <source>%1: not exporting; the stored value of %2 was refused at load, and a profile carrying it would erase a good one when imported</source>
        <translation>%1: no se exporta; el valor guardado de %2 se rechazó al cargar, y un perfil con ese valor borraría uno bueno al importarlo</translation>
    </message>
    <message>
        <source>%1: not exporting; the stored value of %2 was refused at load, and a profile carrying it would erase a good one when imported. Set it again on its project; to leave it empty, set it to anything and then clear it</source>
        <translation>%1: no se exporta; el valor guardado de %2 se rechazó al cargar, y un perfil con ese valor borraría uno bueno al importarlo. Hay que definirlo de nuevo en su proyecto; para dejarlo vacío, definirlo con cualquier valor y luego borrarlo</translation>
    </message>
    <message numerus="yes">
        <source>%1: not exporting; %2 row(s) were refused at load and the profile would be incomplete</source>
        <translation>
            <numerusform>%1: no se exporta; se rechazó %2 fila al cargar y el perfil quedaría incompleto</numerusform>
            <numerusform>%1: no se exporta; se rechazaron %2 filas al cargar y el perfil quedaría incompleto</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>and %1 more file(s) and hidden folder(s), not shown</source>
        <translation>
            <numerusform>y %1 archivo o carpeta oculta más, que no se muestra</numerusform>
            <numerusform>y %1 archivos y carpetas ocultas más, que no se muestran</numerusform>
        </translation>
    </message>
    <message>
        <source>not an absolute path</source>
        <translation>no es una ruta absoluta</translation>
    </message>
    <message numerus="yes">
        <source>%1: a line over %2 characters was cut short</source>
        <translation>
            <numerusform>%1: se recortó una línea de más de %2 carácter</numerusform>
            <numerusform>%1: se recortó una línea de más de %2 caracteres</numerusform>
        </translation>
    </message>
    <message>
        <source>hop target %1 contains a NUL byte</source>
        <translation>el destino %1 contiene un byte NUL</translation>
    </message>
    <message>
        <source>hop target %1 cannot be resolved</source>
        <translation>no se puede resolver el destino %1</translation>
    </message>
    <message>
        <source>hop target %1 is outside the project</source>
        <translation>el destino %1 está fuera del proyecto</translation>
    </message>
    <message>
        <source>hop target %1 is under an excluded directory</source>
        <translation>el destino %1 está dentro de una carpeta excluida</translation>
    </message>
    <message numerus="yes">
        <source>hop target %1 is more than %2 deep</source>
        <translation>
            <numerusform>el destino %1 está a más de %2 nivel de profundidad</numerusform>
            <numerusform>el destino %1 está a más de %2 niveles de profundidad</numerusform>
        </translation>
    </message>
    <message>
        <source>hop target %1 is the launcher itself</source>
        <translation>el destino %1 es el propio lanzador</translation>
    </message>
    <message>
        <source>hop target %1 is a symlink</source>
        <translation>el destino %1 es un enlace simbólico</translation>
    </message>
    <message>
        <source>hop target %1 cannot be examined (%2)</source>
        <translation>no se puede examinar el destino %1 (%2)</translation>
    </message>
    <message numerus="yes">
        <source>%1: %2 more import hop(s) refused</source>
        <translation>
            <numerusform>%1: se rechazó %2 importación más</numerusform>
            <numerusform>%1: se rechazaron %2 importaciones más</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1: stopped following imports after %2 files</source>
        <translation>
            <numerusform>%1: se dejó de seguir las importaciones después de %2 archivo</numerusform>
            <numerusform>%1: se dejó de seguir las importaciones después de %2 archivos</numerusform>
        </translation>
    </message>
    <message>
        <source>systemctl produced no usable JSON (%1)</source>
        <translation>systemctl no devolvió JSON utilizable (%1)</translation>
    </message>
    <message>
        <source>systemctl&apos;s unit list is not a list</source>
        <translation>la lista de unidades de systemctl no es una lista</translation>
    </message>
    <message>
        <source>systemctl failed (%1: %2)</source>
        <translation>systemctl falló (%1: %2)</translation>
    </message>
    <message>
        <source>systemctl is unavailable (%1); no unit is bound</source>
        <translation>systemctl no está disponible (%1); no se vincula ninguna unidad</translation>
    </message>
    <message>
        <source>%1: unit %2 is not a usable unit name</source>
        <translation>%1: la unidad %2 no tiene un nombre utilizable</translation>
    </message>
    <message>
        <source>%1: unit %2 is masked</source>
        <translation>%1: la unidad %2 está enmascarada</translation>
    </message>
    <message>
        <source>%1: unit %2 is not bound to this directory</source>
        <translation>%1: la unidad %2 no está vinculada a esta carpeta</translation>
    </message>
    <message>
        <source>%1: %2 cannot be read (%3)</source>
        <translation>%1: no se puede leer %2 (%3)</translation>
    </message>
    <message>
        <source>%1: %2 is not executable</source>
        <translation>%1: %2 no es ejecutable</translation>
    </message>
    <message>
        <source>%1: %2 cannot be parsed (%3)</source>
        <translation>%1: no se puede interpretar %2 (%3)</translation>
    </message>
    <message>
        <source>%1: %2&apos;s top level is not an object</source>
        <translation>%1: el nivel superior de %2 no es un objeto</translation>
    </message>
    <message>
        <source>%1: package.json has no &apos;scripts&apos; object</source>
        <translation>%1: package.json no tiene un objeto &apos;scripts&apos;</translation>
    </message>
    <message>
        <source>%1: package.json has no usable &apos;dev&apos; or &apos;start&apos; script</source>
        <translation>%1: package.json no tiene un script &apos;dev&apos; o &apos;start&apos; utilizable</translation>
    </message>
    <message>
        <source>%1: package.json&apos;s %2 is not an object</source>
        <translation>%1: %2 en package.json no es un objeto</translation>
    </message>
    <message numerus="yes">
        <source>%1: package.json&apos;s %2 script is over %3 characters and was cut short</source>
        <translation>
            <numerusform>%1: el script %2 de package.json tiene más de %3 carácter y se recortó</numerusform>
            <numerusform>%1: el script %2 de package.json tiene más de %3 caracteres y se recortó</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: %2 is not a regular file</source>
        <translation>%1: %2 no es un archivo normal</translation>
    </message>
    <message numerus="yes">
        <source>%1: holds more than %2 entries; the rest were not examined</source>
        <translation>
            <numerusform>%1: contiene más de %2 elemento; el resto no se examinó</numerusform>
            <numerusform>%1: contiene más de %2 elementos; el resto no se examinó</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: cannot be listed (%2)</source>
        <translation>%1: no se puede ver su contenido (%2)</translation>
    </message>
    <message>
        <source>%1: bin/rails is not executable</source>
        <translation>%1: bin/rails no es ejecutable</translation>
    </message>
    <message numerus="yes">
        <source>%1: holds %2 project files; set a Start command</source>
        <translation>
            <numerusform>%1: contiene %2 archivo de proyecto; hay que definir un comando de inicio</numerusform>
            <numerusform>%1: contiene %2 archivos de proyecto; hay que definir un comando de inicio</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: the project file&apos;s name cannot be used</source>
        <translation>%1: el nombre del archivo de proyecto no se puede usar</translation>
    </message>
    <message numerus="yes">
        <source>%1: only %2 of its %3 Go files were read</source>
        <translation>
            <numerusform>%1: solo se leyó %2 de sus %3 archivos Go</numerusform>
            <numerusform>%1: solo se leyeron %2 de sus %3 archivos Go</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: its Go files are too long to read in full</source>
        <translation>%1: sus archivos Go son demasiado largos para leerlos enteros</translation>
    </message>
    <message>
        <source>%1: composer.json&apos;s %2 script serves no regular file of the project</source>
        <translation>%1: el script %2 de composer.json no sirve ningún archivo normal del proyecto</translation>
    </message>
    <message>
        <source>%1: %2 uses extends, include, &lt;&lt; or a one-line map, which this app does not read, and no other service in it is a web server</source>
        <translation>%1: %2 usa extends, include, &lt;&lt; o un mapa en una sola línea, que esta aplicación no lee, y ningún otro de sus servicios es un servidor web</translation>
    </message>
    <message>
        <source>%1: the web server in %2 has a profiles key, so docker compose up alone does not start it</source>
        <translation>%1: el servidor web de %2 tiene una clave profiles, así que docker compose up por sí solo no lo inicia</translation>
    </message>
    <message>
        <source>%1: %2 puts a service on this computer&apos;s own network (network_mode: host), so Docker does not say which port it uses</source>
        <translation>%1: %2 pone un servicio en la red propia de este equipo (network_mode: host), así que Docker no dice qué puerto usa</translation>
    </message>
    <message>
        <source>%1: %2 may give its port by extends, include, an alias, an x- key or no services key, which this app does not read, so its port is not known</source>
        <translation>%1: %2 puede indicar su puerto con extends, include, un alias, una clave x- o sin clave services, que esta aplicación no lee, así que no se conoce su puerto</translation>
    </message>
    <message>
        <source>%1, %2</source>
        <translation>%1, %2</translation>
    </message>
    <message>
        <source>%1 from %2</source>
        <translation>%1 de %2</translation>
    </message>
    <message>
        <source>%1: port sources disagree; using %2 from %3, also %4</source>
        <translation>%1: las fuentes del puerto no coinciden; se usa %2 de %3, también hay %4</translation>
    </message>
    <message numerus="yes">
        <source>and %1 more problem(s), not shown</source>
        <translation>
            <numerusform>y %1 problema más, que no se muestra</numerusform>
            <numerusform>y %1 problemas más, que no se muestran</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: is a symlink, refused</source>
        <translation>%1: es un enlace simbólico; se rechazó</translation>
    </message>
    <message>
        <source>%1: is not a directory</source>
        <translation>%1: no es una carpeta</translation>
    </message>
    <message>
        <source>%1: is this application&apos;s own directory</source>
        <translation>%1: es la carpeta de esta misma aplicación</translation>
    </message>
    <message>
        <source>%1: already scanned under another root</source>
        <translation>%1: ya se examinó dentro de otra carpeta de búsqueda</translation>
    </message>
    <message>
        <source>%1: cannot be examined (no answer in time)</source>
        <translation>%1: no se puede examinar (no respondió a tiempo)</translation>
    </message>
    <message>
        <source>%1: no launcher matched</source>
        <translation>%1: no se encontró ningún lanzador</translation>
    </message>
    <message>
        <source>a scan root cannot start or end with whitespace, or contain a line break</source>
        <translation>una carpeta de búsqueda no puede empezar ni terminar con espacios, ni contener un salto de línea</translation>
    </message>
    <message>
        <source>a scan root cannot hold a NUL or text that is not UTF-8</source>
        <translation>una carpeta de búsqueda no puede contener un NUL ni texto que no sea UTF-8</translation>
    </message>
    <message>
        <source>a scan root must be an absolute path</source>
        <translation>una carpeta de búsqueda debe ser una ruta absoluta</translation>
    </message>
    <message>
        <source>%1: is not valid UTF-8 (%2)</source>
        <translation>%1: no es UTF-8 válido (%2)</translation>
    </message>
    <message>
        <source>refusing to drive %1: not a drivable unit name</source>
        <translation>no se controla %1: no es un nombre de unidad que se pueda controlar</translation>
    </message>
    <message>
        <source>systemctl is not installed</source>
        <translation>systemctl no está instalado</translation>
    </message>
    <message numerus="yes">
        <source>systemctl %1 did not finish within %2 seconds</source>
        <translation>
            <numerusform>systemctl %1 no terminó en %2 segundo</numerusform>
            <numerusform>systemctl %1 no terminó en %2 segundos</numerusform>
        </translation>
    </message>
    <message>
        <source>systemctl %1 failed</source>
        <translation>systemctl %1 falló</translation>
    </message>
    <message>
        <source>refusing %1: not a drivable unit name</source>
        <translation>se rechaza %1: no es un nombre de unidad que se pueda controlar</translation>
    </message>
    <message>
        <source>no folder for systemd drop-ins: %1</source>
        <translation>no hay carpeta para los archivos complementarios de systemd: %1</translation>
    </message>
    <message>
        <source>systemd did not read the port setting written to %1; XDG_CONFIG_HOME may differ between this app and your user&apos;s service manager</source>
        <translation>systemd no leyó el ajuste de puerto escrito en %1; XDG_CONFIG_HOME puede ser distinto en esta aplicación y en el gestor de servicios del usuario</translation>
    </message>
    <message>
        <source>could not remove %1 (%2)</source>
        <translation>no se pudo eliminar %1 (%2)</translation>
    </message>
    <message>
        <source>theme: %1 is not a string</source>
        <translation>theme: %1 no es una cadena</translation>
    </message>
    <message>
        <source>theme: %1 is not a usable id</source>
        <translation>theme: %1 no es un identificador utilizable</translation>
    </message>
    <message>
        <source>%1: %2 is outside %3-%4</source>
        <translation>%1: %2 está fuera de %3-%4</translation>
    </message>
    <message>
        <source>%1: %2 is not true or false</source>
        <translation>%1: %2 no es true ni false</translation>
    </message>
    <message>
        <source>update_skip: %1 is not a version such as 0.6.0</source>
        <translation>update_skip: %1 no es una versión como 0.6.0</translation>
    </message>
    <message>
        <source>language: %1 is not a language code such as de or pt_BR</source>
        <translation>language: %1 no es un código de idioma como de o pt_BR</translation>
    </message>
    <message>
        <source>error_markers: %1 is not a list of strings</source>
        <translation>error_markers: %1 no es una lista de cadenas</translation>
    </message>
    <message>
        <source>error_markers has an entry that cannot be written as UTF-8</source>
        <translation>error_markers tiene una entrada que no se puede escribir en UTF-8</translation>
    </message>
    <message numerus="yes">
        <source>error_markers has more than %1 entries</source>
        <translation>
            <numerusform>error_markers tiene más de %1 entrada</numerusform>
            <numerusform>error_markers tiene más de %1 entradas</numerusform>
        </translation>
    </message>
    <message>
        <source>error_markers has an empty entry, which would match every line</source>
        <translation>error_markers tiene una entrada vacía, que coincidiría con todas las líneas</translation>
    </message>
    <message>
        <source>error_markers has an entry with a control character</source>
        <translation>error_markers tiene una entrada con un carácter de control</translation>
    </message>
    <message numerus="yes">
        <source>error_markers has an entry longer than %1 characters</source>
        <translation>
            <numerusform>error_markers tiene una entrada de más de %1 carácter</numerusform>
            <numerusform>error_markers tiene una entrada de más de %1 caracteres</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: %2 is not a whole number of pixels</source>
        <translation>%1: %2 no es un número entero de píxeles</translation>
    </message>
    <message>
        <source>%1: %2 is not a whole coordinate</source>
        <translation>%1: %2 no es una coordenada entera</translation>
    </message>
    <message>
        <source>%1: %2 is not a whole percentage</source>
        <translation>%1: %2 no es un porcentaje entero</translation>
    </message>
    <message>
        <source>%1: %2 is not a whole number of milliseconds</source>
        <translation>%1: %2 no es un número entero de milisegundos</translation>
    </message>
    <message>
        <source>%1: %2 is not a whole number of mebibytes</source>
        <translation>%1: %2 no es un número entero de mebibytes</translation>
    </message>
    <message>
        <source>using the default</source>
        <translation>se usa el valor predeterminado</translation>
    </message>
    <message>
        <source>text_scale %1 is not one of the offered sizes %2</source>
        <translation>text_scale %1 no es uno de los tamaños disponibles: %2</translation>
    </message>
    <message>
        <source>using %1</source>
        <translation>se usa %1</translation>
    </message>
    <message>
        <source>skipping nothing</source>
        <translation>no se omite ninguna</translation>
    </message>
    <message>
        <source>%1: schema_version is %2, newer than %3; using defaults and not writing over it</source>
        <translation>%1: schema_version es %2, más nuevo que %3; se usan los valores predeterminados y no se sobrescribe</translation>
    </message>
    <message>
        <source>%1: schema_version is %2, not %3; read as version %3</source>
        <translation>%1: schema_version es %2, no %3; se lee como versión %3</translation>
    </message>
    <message>
        <source>unrecognised keys could not be kept (%1)</source>
        <translation>no se pudieron conservar las claves no reconocidas (%1)</translation>
    </message>
    <message>
        <source>%1: is %2, not an object</source>
        <translation>%1: es %2, no un objeto</translation>
    </message>
    <message>
        <source>%1: is not valid JSON (%2)</source>
        <translation>%1: no es JSON válido (%2)</translation>
    </message>
    <message>
        <source>%1: not a JSON object</source>
        <translation>%1: no es un objeto JSON</translation>
    </message>
    <message>
        <source>%1: repeats the key %2; %3</source>
        <translation>%1: repite la clave %2; %3</translation>
    </message>
    <message>
        <source>%1: schema_version %2 is not %3; %4</source>
        <translation>%1: schema_version %2 no es %3; %4</translation>
    </message>
    <message>
        <source>cannot be serialised (%1)</source>
        <translation>no se puede serializar (%1)</translation>
    </message>
    <message>
        <source>trusting nothing in it</source>
        <translation>no se confía en nada de su contenido</translation>
    </message>
    <message>
        <source>%1: no &quot;confirmed&quot; object</source>
        <translation>%1: no hay un objeto &quot;confirmed&quot;</translation>
    </message>
    <message>
        <source>%1: not an absolute path; dropped</source>
        <translation>%1: no es una ruta absoluta; se descartó</translation>
    </message>
    <message>
        <source>%1: not a launcher fingerprint; dropped</source>
        <translation>%1: no es una huella de lanzador; se descartó</translation>
    </message>
    <message>
        <source>%1: &quot;commands&quot; is not an object; dropped</source>
        <translation>%1: &quot;commands&quot; no es un objeto; se descartó</translation>
    </message>
    <message>
        <source>%1: not an absolute path; commands dropped</source>
        <translation>%1: no es una ruta absoluta; se descartaron los comandos</translation>
    </message>
    <message>
        <source>%1: commands are not a list; dropped</source>
        <translation>%1: los comandos no son una lista; se descartaron</translation>
    </message>
    <message>
        <source>%1: not a command fingerprint; dropped</source>
        <translation>%1: no es una huella de comando; se descartó</translation>
    </message>
    <message>
        <source>not saved, so this lasts until the app closes: %1</source>
        <translation>no se guardó, así que solo vale hasta cerrar la aplicación: %1</translation>
    </message>
    <message>
        <source>port %1 is already bound</source>
        <translation>el puerto %1 ya está ocupado</translation>
    </message>
    <message>
        <source>socket %1 is already in use</source>
        <translation>el socket %1 ya está en uso</translation>
    </message>
    <message>
        <source>%1 is already running under this manager</source>
        <translation>%1 ya está en marcha desde esta aplicación</translation>
    </message>
    <message>
        <source>%1 is still stopping</source>
        <translation>%1 aún se está deteniendo</translation>
    </message>
    <message numerus="yes">
        <source>%1: %2 process(es) survived the last stop and are still running: %3</source>
        <translation>
            <numerusform>%1: %2 proceso sobrevivió a la última detención y sigue en marcha: %3</numerusform>
            <numerusform>%1: %2 procesos sobrevivieron a la última detención y siguen en marcha: %3</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 is already being started</source>
        <translation>%1 ya se está iniciando</translation>
    </message>
    <message>
        <source>the app is closing</source>
        <translation>la aplicación se está cerrando</translation>
    </message>
    <message numerus="yes">
        <source>%1 stopped, but %2 process(es) could not be signalled: %3</source>
        <translation>
            <numerusform>%1 se detuvo, pero no se pudo enviar la señal a %2 proceso: %3</numerusform>
            <numerusform>%1 se detuvo, pero no se pudo enviar la señal a %2 procesos: %3</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 stopped, but %2 process(es) in its group were still running afterwards: %3</source>
        <translation>
            <numerusform>%1 se detuvo, pero %2 proceso de su grupo seguía en marcha después: %3</numerusform>
            <numerusform>%1 se detuvo, pero %2 procesos de su grupo seguían en marcha después: %3</numerusform>
        </translation>
    </message>
    <message>
        <source>could not check port %1 after stopping: %2</source>
        <translation>no se pudo comprobar el puerto %1 después de detener: %2</translation>
    </message>
    <message>
        <source>%1 stopped, but port %2 is still bound; nothing was signalled for whatever holds it</source>
        <translation>%1 se detuvo, pero el puerto %2 sigue ocupado; no se envió ninguna señal a lo que lo ocupa</translation>
    </message>
    <message>
        <source>could not check %1 after stopping: %2</source>
        <translation>no se pudo comprobar %1 después de detener: %2</translation>
    </message>
    <message>
        <source>could not check %1 after stopping</source>
        <translation>no se pudo comprobar %1 después de detener</translation>
    </message>
    <message>
        <source>%1 stopped, but %2 is still in use</source>
        <translation>%1 se detuvo, pero %2 sigue en uso</translation>
    </message>
    <message>
        <source>The file is not saved as UTF-8 text.</source>
        <translation>El archivo no está guardado como texto UTF-8.</translation>
    </message>
    <message>
        <source>The file has a typing mistake near line %1, or the line above it, often a missing or extra comma or quote mark.</source>
        <translation>El archivo tiene una errata cerca de la línea %1, o en la línea anterior; a menudo falta o sobra una coma o unas comillas.</translation>
    </message>
    <message>
        <source>The file has a typing mistake near line %1, often a missing or extra comma or quote mark.</source>
        <translation>El archivo tiene una errata cerca de la línea %1; a menudo falta o sobra una coma o unas comillas.</translation>
    </message>
    <message>
        <source>The file holds something no theme file needs.</source>
        <translation>El archivo contiene algo que ningún archivo de tema necesita.</translation>
    </message>
    <message>
        <source>This is not a theme file.</source>
        <translation>Este no es un archivo de tema.</translation>
    </message>
    <message>
        <source>The file cannot be read: %1.</source>
        <translation>No se puede leer el archivo: %1.</translation>
    </message>
    <message>
        <source>This theme was made for a newer version of this app.</source>
        <translation>Este tema se hizo para una versión más nueva de esta aplicación.</translation>
    </message>
    <message numerus="yes">
        <source>And %1 more problem(s).</source>
        <translation>
            <numerusform>Y %1 problema más.</numerusform>
            <numerusform>Y %1 problemas más.</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>And %1 more ignored.</source>
        <translation>
            <numerusform>Y %1 más sin tener en cuenta.</numerusform>
            <numerusform>Y %1 más sin tener en cuenta.</numerusform>
        </translation>
    </message>
    <message>
        <source>“%1” is given twice.</source>
        <translation>«%1» aparece dos veces.</translation>
    </message>
    <message>
        <source>“schema_version” is missing.</source>
        <translation>Falta «schema_version».</translation>
    </message>
    <message>
        <source>“schema_version” must be the number %1.</source>
        <translation>«schema_version» debe ser el número %1.</translation>
    </message>
    <message>
        <source>“is_dark” is missing.</source>
        <translation>Falta «is_dark».</translation>
    </message>
    <message>
        <source>“is_dark” must be true or false, without quote marks.</source>
        <translation>«is_dark» debe ser true o false, sin comillas.</translation>
    </message>
    <message>
        <source>“%1” is not part of a theme and was ignored.</source>
        <translation>«%1» no forma parte de un tema y no se tuvo en cuenta.</translation>
    </message>
    <message>
        <source>“colours” is missing.</source>
        <translation>Falta «colours».</translation>
    </message>
    <message>
        <source>“%1” must be spelled “colours” here.</source>
        <translation>Aquí hay que escribir «colours» en lugar de «%1».</translation>
    </message>
    <message>
        <source>“%1” must hold the colours, between { and }.</source>
        <translation>«%1» debe contener los colores, entre { y }.</translation>
    </message>
    <message>
        <source>“name” is missing.</source>
        <translation>Falta «name».</translation>
    </message>
    <message>
        <source>“name” must be text in quote marks.</source>
        <translation>«name» debe ser un texto entre comillas.</translation>
    </message>
    <message numerus="yes">
        <source>“name” is longer than %1 characters.</source>
        <translation>
            <numerusform>«name» tiene más de %1 carácter.</numerusform>
            <numerusform>«name» tiene más de %1 caracteres.</numerusform>
        </translation>
    </message>
    <message>
        <source>“name” must hold at least one letter or digit.</source>
        <translation>«name» debe contener al menos una letra o un número.</translation>
    </message>
    <message>
        <source>The colour “%1” is missing.</source>
        <translation>Falta el color «%1».</translation>
    </message>
    <message>
        <source>The colour “%1” is %2; write it as # and six digits or letters a to f, in quote marks, such as &quot;#1b2a44&quot;.</source>
        <translation>El color «%1» es %2; hay que escribirlo como # y seis cifras o letras de la a a la f, entre comillas, por ejemplo &quot;#1b2a44&quot;.</translation>
    </message>
    <message>
        <source>The colour “%1” is not text; write it as # and six digits or letters a to f, in quote marks, such as &quot;#1b2a44&quot;.</source>
        <translation>El color «%1» no es texto; hay que escribirlo como # y seis cifras o letras de la a a la f, entre comillas, por ejemplo &quot;#1b2a44&quot;.</translation>
    </message>
    <message>
        <source>The colour “%1” is missing, so “%2” is used.</source>
        <translation>Falta el color «%1», así que se usa «%2».</translation>
    </message>
    <message>
        <source>The colour “%1” is not used and was ignored.</source>
        <translation>El color «%1» no se usa y no se tuvo en cuenta.</translation>
    </message>
    <message>
        <source>The folder of your own themes, %1, could not be read, so they are not in the list: %2</source>
        <translation>No se pudo leer la carpeta de temas propios, %1, así que no están en la lista: %2</translation>
    </message>
    <message numerus="yes">
        <source>It was not read: the app reads only %1 theme files.</source>
        <translation>
            <numerusform>No se leyó: la aplicación solo lee %1 archivo de tema.</numerusform>
            <numerusform>No se leyó: la aplicación solo lee %1 archivos de tema.</numerusform>
        </translation>
    </message>
    <message>
        <source>Its name was changed by hand, or it was copied here; use Import a theme.</source>
        <translation>Se le cambió el nombre a mano, o se copió aquí a mano; hay que usar Importar un tema.</translation>
    </message>
    <message numerus="yes">
        <source>The app keeps at most %1 theme files, and there are %2. Remove one first, under Settings &gt; Theme &gt; Remove a theme.</source>
        <translation>
            <numerusform>La aplicación guarda como máximo %1 archivo de tema, y hay %2. Primero hay que quitar uno, en Ajustes &gt; Tema &gt; Quitar un tema.</numerusform>
            <numerusform>La aplicación guarda como máximo %1 archivos de tema, y hay %2. Primero hay que quitar uno, en Ajustes &gt; Tema &gt; Quitar un tema.</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>The app keeps at most %1 theme files, and there are %2. Remove %3 first, under Settings &gt; Theme &gt; Remove a theme.</source>
        <translation>
            <numerusform>La aplicación guarda como máximo %1 archivo de tema, y hay %2. Primero hay que quitar %3, en Ajustes &gt; Tema &gt; Quitar un tema.</numerusform>
            <numerusform>La aplicación guarda como máximo %1 archivos de tema, y hay %2. Primero hay que quitar %3, en Ajustes &gt; Tema &gt; Quitar un tema.</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: is not a file in the folder</source>
        <translation>%1: no es un archivo de la carpeta</translation>
    </message>
    <message>
        <source>%1: could not be deleted (%2)</source>
        <translation>%1: no se pudo eliminar (%2)</translation>
    </message>
    <message>
        <source>The desktop&apos;s bin did not take %1, so nothing was deleted.</source>
        <translation>La papelera del escritorio no aceptó %1, así que no se eliminó nada.</translation>
    </message>
    <message>
        <source>High contrast (light)</source>
        <translation>Alto contraste (claro)</translation>
    </message>
    <message>
        <source>High contrast (dark)</source>
        <translation>Alto contraste (oscuro)</translation>
    </message>
    <message>
        <source>%1 has not been confirmed for this project</source>
        <translation>%1 no se ha confirmado para este proyecto</translation>
    </message>
    <message>
        <source>package.json has no readable `%1` script, or a script or a settings file around it could not be read</source>
        <translation>package.json no tiene un script `%1` legible, o no se pudo leer un script o un archivo de ajustes relacionado</translation>
    </message>
    <message>
        <source>%1 is unreadable, so a change to it could not re-arm the trust gate</source>
        <translation>%1 no se puede leer, así que si cambiara no se volvería a pedir confirmación</translation>
    </message>
    <message>
        <source>%1 is too long to show you before you say yes. Make it shorter, or put the command in a file called start.sh and use ./start.sh</source>
        <translation>%1 es demasiado largo para mostrarlo antes de aceptar. Hay que acortarlo, o poner el comando en un archivo llamado start.sh y usar ./start.sh</translation>
    </message>
    <message>
        <source>`%1` can mean two different files, because this program may ignore a link before `..`. Write the path without `..`</source>
        <translation>`%1` puede referirse a dos archivos distintos, porque este programa puede ignorar un enlace delante de `..`. Hay que escribir la ruta sin `..`</translation>
    </message>
    <message>
        <source>the app cannot check what `%1` runs. It can check a file of the project (./serve.sh, with any options), one file with no options after a program known to run it (python3 app.py), `npm start`, `npm run` and a script name (or pnpm, yarn, bun), `make` and a target with no options, and some frameworks&apos; own commands. For anything else, put the command in a file called start.sh and use ./start.sh</source>
        <translation>la aplicación no puede comprobar qué ejecuta `%1`. Puede comprobar un archivo del proyecto (./serve.sh, con cualquier opción), un archivo sin opciones detrás de un programa que se sabe que lo ejecuta (python3 app.py), `npm start`, `npm run` y el nombre de un script (o pnpm, yarn, bun), `make` y un objetivo sin opciones, y los comandos propios de algunos frameworks. Para cualquier otra cosa, hay que poner el comando en un archivo llamado start.sh y usar ./start.sh</translation>
    </message>
    <message>
        <source>cannot resolve %1: %2</source>
        <translation>no se puede resolver %1: %2</translation>
    </message>
    <message>
        <source>%1 resolves to %2, outside the project directory</source>
        <translation>%1 lleva a %2, fuera de la carpeta del proyecto</translation>
    </message>
    <message>
        <source>%1 is not a regular file</source>
        <translation>%1 no es un archivo normal</translation>
    </message>
    <message numerus="yes">
        <source>%1 is larger than %2 bytes, so it cannot be fingerprinted whole and a change past the cap would not re-arm the trust gate</source>
        <translation>
            <numerusform>%1 ocupa más de %2 byte, así que no se puede comprobar entero, y si cambiara pasado ese límite no se volvería a pedir confirmación</numerusform>
            <numerusform>%1 ocupa más de %2 bytes, así que no se puede comprobar entero, y si cambiara pasado ese límite no se volvería a pedir confirmación</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 is group- or other-writable: another account could change what it says after you confirm it. To fix this, run: %2</source>
        <translation>el grupo u otros usuarios pueden escribir en %1: otra cuenta podría cambiar su contenido después de confirmarlo. Para corregirlo, ejecutar: %2</translation>
    </message>
    <message>
        <source>%1 is owned by uid %2, who can rewrite it after it is confirmed</source>
        <translation>%1 pertenece al uid %2, que puede reescribirlo después de confirmarlo</translation>
    </message>
    <message>
        <source>cannot read %1: %2</source>
        <translation>no se puede leer %1: %2</translation>
    </message>
    <message>
        <source>%1: too many levels of symbolic links</source>
        <translation>%1: demasiados niveles de enlaces simbólicos</translation>
    </message>
    <message>
        <source>%1 is owned by uid %2, who can replace the launcher after it is confirmed</source>
        <translation>%1 pertenece al uid %2, que puede reemplazar el lanzador después de confirmarlo</translation>
    </message>
    <message>
        <source>%1 is group- or other-writable without the sticky bit: another account could replace a file in it after you confirm it. To fix this, run: %2</source>
        <translation>el grupo u otros usuarios pueden escribir en %1, que no tiene el bit «sticky»: otra cuenta podría reemplazar un archivo de esa carpeta después de confirmarlo. Para corregirlo, ejecutar: %2</translation>
    </message>
    <message>
        <source>(this file is used; what it holds is not shown)</source>
        <translation>(este archivo se usa; su contenido no se muestra)</translation>
    </message>
    <message>
        <source>“%1” is the name of a theme that comes with the app. Give yours another name.</source>
        <translation>«%1» es el nombre de un tema que viene con la aplicación. Hay que dar otro nombre al tema propio.</translation>
    </message>
</context>
<context>
    <name>FirstRunDialog</name>
    <message>
        <source>%1 — %2, port not found</source>
        <translation>%1 — %2, puerto no encontrado</translation>
    </message>
    <message>
        <source>%1 — %2, port %3</source>
        <translation>%1 — %2, puerto %3</translation>
    </message>
    <message>
        <source>Projects found</source>
        <translation>Proyectos encontrados</translation>
    </message>
    <message>
        <source>Services could not be checked, so no project is ticked. Tick each project you want in the list. The others are hidden: tick Show hidden projects in the View menu to see them. Nothing is saved until you press Save.</source>
        <translation>No se pudieron comprobar los servicios, así que no hay ningún proyecto marcado. Marcar en la lista los que interesen. Los demás quedan ocultos: para verlos, marcar Mostrar los proyectos ocultos en el menú Ver. No se guarda nada hasta pulsar Guardar.</translation>
    </message>
    <message>
        <source>Untick any project you do not want in the list. It is then hidden: tick Show hidden projects in the View menu to see it. Nothing is saved until you press Save.</source>
        <translation>Desmarcar los proyectos que no interesen en la lista. Quedan entonces ocultos: para verlos, marcar Mostrar los proyectos ocultos en el menú Ver. No se guarda nada hasta pulsar Guardar.</translation>
    </message>
    <message>
        <source>No projects were found. Save keeps an empty list, so the next start does not scan again; Rescan looks again at any time.</source>
        <translation>No se encontró ningún proyecto. Guardar conserva una lista vacía, así que la próxima vez no se buscará al abrir; Volver a buscar repite la búsqueda en cualquier momento.</translation>
    </message>
    <message>
        <source>Not added, or not fully read:</source>
        <translation>No añadidos, o no leídos por completo:</translation>
    </message>
    <message>
        <source>Services could not be checked</source>
        <translation>No se pudieron comprobar los servicios</translation>
    </message>
    <message>
        <source>&amp;Save</source>
        <translation>&amp;Guardar</translation>
    </message>
    <message>
        <source>&amp;Not now</source>
        <translation>&amp;Ahora no</translation>
    </message>
    <message>
        <source>Ticked: %1 of %2</source>
        <translation>Marcados: %1 de %2</translation>
    </message>
</context>
<context>
    <name>LogPanel</name>
    <message>
        <source>Last error: %1</source>
        <translation>Último error: %1</translation>
    </message>
    <message>
        <source>Copied the last error: %1</source>
        <translation>Se copió el último error: %1</translation>
    </message>
    <message>
        <source>No match for %1.</source>
        <translation>No se encontró %1.</translation>
    </message>
    <message>
        <source>Found: %1</source>
        <translation>Encontrado: %1</translation>
    </message>
    <message>
        <source>Searched from the bottom again. Found: %1</source>
        <translation>La búsqueda siguió desde el final. Encontrado: %1</translation>
    </message>
    <message>
        <source>Searched from the top again. Found: %1</source>
        <translation>La búsqueda siguió desde el principio. Encontrado: %1</translation>
    </message>
    <message>
        <source>No error lines in this output.</source>
        <translation>No hay líneas de error en esta salida.</translation>
    </message>
    <message>
        <source>The system journal cannot be read here, so this service&apos;s output cannot be shown.</source>
        <translation>Aquí no se puede leer el registro del sistema, así que no se puede mostrar la salida de este servicio.</translation>
    </message>
    <message>
        <source>Docker cannot be run here, so this project&apos;s output cannot be shown.</source>
        <translation>Aquí no se puede ejecutar Docker, así que no se puede mostrar la salida de este proyecto.</translation>
    </message>
    <message>
        <source>%1 is not a valid unit name, so its output cannot be shown.</source>
        <translation>%1 no es un nombre de unidad válido, así que no se puede mostrar su salida.</translation>
    </message>
    <message>
        <source>The journal reader failed: %1</source>
        <translation>Falló el lector del registro del sistema: %1</translation>
    </message>
    <message>
        <source>The journal reader stopped (exit %1).</source>
        <translation>El lector del registro del sistema se detuvo (código de salida %1).</translation>
    </message>
    <message>
        <source>Docker has no more output to give (exit %1). Its containers have stopped, or Docker has.</source>
        <translation>Docker no tiene más salida que mostrar (código de salida %1). Se han detenido sus contenedores, o el propio Docker.</translation>
    </message>
    <message>
        <source>Docker&apos;s output cannot be read: %1</source>
        <translation>No se puede leer la salida de Docker: %1</translation>
    </message>
    <message>
        <source>The log file cannot be read: %1</source>
        <translation>No se puede leer el archivo de registro: %1</translation>
    </message>
    <message>
        <source>There is no output to show for this project.</source>
        <translation>No hay salida que mostrar de este proyecto.</translation>
    </message>
    <message>
        <source>This server was not started by this app, so its output is not available here. Anything below is from earlier runs this app started.</source>
        <translation>Este servidor no se inició desde esta aplicación, así que su salida no está disponible aquí. Lo que aparece abajo es de veces anteriores en que sí se inició desde ella.</translation>
    </message>
    <message>
        <source>Following new output.</source>
        <translation>Se muestra la salida nueva a medida que llega.</translation>
    </message>
    <message>
        <source>Paused while you read earlier output. Press Ctrl+End to follow new output again.</source>
        <translation>En pausa para leer la salida anterior. Con Ctrl+Fin se vuelve a seguir la salida nueva.</translation>
    </message>
    <message>
        <source>Showing only the lines that look like errors.</source>
        <translation>Solo se muestran las líneas que parecen errores.</translation>
    </message>
    <message>
        <source>Output of %1</source>
        <translation>Salida de %1</translation>
    </message>
    <message>
        <source>Close</source>
        <translation>Cerrar</translation>
    </message>
    <message>
        <source>Close the output of %1</source>
        <translation>Cerrar la salida de %1</translation>
    </message>
    <message>
        <source>Jump to last &amp;error</source>
        <translation>Ir al último &amp;error</translation>
    </message>
    <message>
        <source>Jump to the last error in the output of %1</source>
        <translation>Ir al último error en la salida de %1</translation>
    </message>
    <message>
        <source>&amp;Copy last error</source>
        <translation>&amp;Copiar el último error</translation>
    </message>
    <message>
        <source>Copy the last error in the output of %1</source>
        <translation>Copiar el último error de la salida de %1</translation>
    </message>
    <message>
        <source>F&amp;ind:</source>
        <translation>&amp;Buscar:</translation>
    </message>
    <message>
        <source>Find in the output of %1</source>
        <translation>Buscar en la salida de %1</translation>
    </message>
    <message>
        <source>Find &amp;next</source>
        <translation>Buscar &amp;siguiente</translation>
    </message>
    <message>
        <source>F3, or Enter in the find box</source>
        <translation>F3, o Intro en el cuadro de búsqueda</translation>
    </message>
    <message>
        <source>Find &amp;previous</source>
        <translation>Buscar &amp;anterior</translation>
    </message>
    <message>
        <source>Shift+F3</source>
        <translation>Mayús+F3</translation>
    </message>
    <message>
        <source>Errors &amp;only</source>
        <translation>S&amp;olo errores</translation>
    </message>
    <message>
        <source>Hide every line that does not look like an error.</source>
        <translation>Oculta todas las líneas que no parecen errores.</translation>
    </message>
    <message>
        <source>No error lines yet.</source>
        <translation>Aún no hay líneas de error.</translation>
    </message>
    <message>
        <source>No output yet.</source>
        <translation>Aún no hay salida.</translation>
    </message>
</context>
<context>
    <name>PortLookupDialog</name>
    <message>
        <source>What&apos;s using a port?</source>
        <translation>Qué programa usa un puerto</translation>
    </message>
    <message>
        <source>&amp;Port:</source>
        <translation>&amp;Puerto:</translation>
    </message>
    <message>
        <source>Copy &amp;answer</source>
        <translation>Copiar la &amp;respuesta</translation>
    </message>
    <message>
        <source>Type a port number from %1 to %2.</source>
        <translation>Escribir un número de puerto de %1 a %2.</translation>
    </message>
</context>
<context>
    <name>ProjectRow</name>
    <message>
        <source>Suggested: %1, free and used by no other project.</source>
        <translation>Sugerencia: %1, libre y sin usar en otros proyectos.</translation>
    </message>
    <message>
        <source>Now port %1. Suggested: %2, free and used by no other project.</source>
        <translation>Puerto actual: %1. Sugerencia: %2, libre y sin usar en otros proyectos.</translation>
    </message>
    <message>
        <source>Not started when you logged in: %1. Each one&apos;s row says why.</source>
        <translation>Sin iniciar al abrir la sesión: %1. En la fila de cada proyecto se explica por qué.</translation>
    </message>
    <message>
        <source>Stopped on its own: %1. Its log says why.</source>
        <translation>Detención inesperada: %1. En el registro se explica por qué.</translation>
    </message>
    <message numerus="yes">
        <source>%1 new</source>
        <translation>
            <numerusform>%1 nuevo</numerusform>
            <numerusform>%1 nuevos</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 changed</source>
        <translation>
            <numerusform>%1 con cambios</numerusform>
            <numerusform>%1 con cambios</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 port no longer detected</source>
        <translation>
            <numerusform>%1 puerto ya no detectado</numerusform>
            <numerusform>%1 puertos ya no detectados</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 override differs</source>
        <translation>
            <numerusform>%1 con un ajuste propio distinto</numerusform>
            <numerusform>%1 con un ajuste propio distinto</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 duplicate</source>
        <translation>
            <numerusform>%1 duplicado</numerusform>
            <numerusform>%1 duplicados</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 missing</source>
        <translation>
            <numerusform>%1 no encontrado</numerusform>
            <numerusform>%1 no encontrados</numerusform>
        </translation>
    </message>
    <message>
        <source>, </source>
        <comment>list separator</comment>
        <translation>, </translation>
    </message>
    <message>
        <source>Rescan: no changes</source>
        <translation>Búsqueda: sin cambios</translation>
    </message>
    <message>
        <source>Rescan: %1</source>
        <translation>Búsqueda: %1</translation>
    </message>
    <message>
        <source>Import: no changes</source>
        <translation>Importación: sin cambios</translation>
    </message>
    <message>
        <source>Import: %1</source>
        <translation>Importación: %1</translation>
    </message>
    <message>
        <source>The processes keep changing while you decide. %1&apos;s socket is held by these right now. Stop the ones listed? A process that starts after this is not stopped.</source>
        <translation>Los procesos siguen cambiando mientras se espera la respuesta. Ahora mismo, estos ocupan el socket de %1. ¿Detener los de la lista? Un proceso que se inicie después no se detendrá.</translation>
    </message>
    <message>
        <source>The processes keep changing while you decide. %1&apos;s port is held by these right now. Stop the ones listed? A process that starts after this is not stopped.</source>
        <translation>Los procesos siguen cambiando mientras se espera la respuesta. Ahora mismo, estos ocupan el puerto de %1. ¿Detener los de la lista? Un proceso que se inicie después no se detendrá.</translation>
    </message>
    <message>
        <source>The processes changed while you were deciding. %1&apos;s socket is now held by these. Stop all of them?</source>
        <translation>Los procesos cambiaron mientras se esperaba la respuesta. Ahora, estos ocupan el socket de %1. ¿Detenerlos todos?</translation>
    </message>
    <message>
        <source>The processes changed while you were deciding. %1&apos;s port is now held by these. Stop all of them?</source>
        <translation>Los procesos cambiaron mientras se esperaba la respuesta. Ahora, estos ocupan el puerto de %1. ¿Detenerlos todos?</translation>
    </message>
    <message>
        <source>%1&apos;s socket is held by a server this manager did not start. Stopping it stops all of these processes:</source>
        <translation>El socket de %1 lo ocupa un servidor que no se inició desde esta aplicación. Al detenerlo se detienen todos estos procesos:</translation>
    </message>
    <message>
        <source>%1&apos;s port is held by a server this manager did not start. Stopping it stops all of these processes:</source>
        <translation>El puerto de %1 lo ocupa un servidor que no se inició desde esta aplicación. Al detenerlo se detienen todos estos procesos:</translation>
    </message>
    <message>
        <source>The search for browsers was cut short, so some may be missing from the browser lists</source>
        <translation>La búsqueda de navegadores quedó incompleta, así que puede que falten algunos en las listas de navegadores</translation>
    </message>
    <message>
        <source>The text size cannot be changed on this desktop</source>
        <translation>En este escritorio no se puede cambiar el tamaño del texto</translation>
    </message>
    <message>
        <source>The text size could not be saved: %1</source>
        <translation>No se pudo guardar el tamaño del texto: %1</translation>
    </message>
    <message>
        <source>The text size was saved, but may not survive a crash: %1</source>
        <translation>El tamaño del texto se guardó, pero podría perderse si el equipo falla: %1</translation>
    </message>
    <message>
        <source>an internal error, recorded in the log</source>
        <translation>error interno, anotado en el registro</translation>
    </message>
    <message>
        <source>&amp;File</source>
        <translation>&amp;Archivo</translation>
    </message>
    <message>
        <source>&amp;Rescan projects</source>
        <translation>&amp;Volver a buscar proyectos</translation>
    </message>
    <message>
        <source>&amp;Export profile...</source>
        <translation>&amp;Exportar perfil...</translation>
    </message>
    <message>
        <source>&amp;Import profile...</source>
        <translation>&amp;Importar perfil...</translation>
    </message>
    <message>
        <source>&amp;Quit</source>
        <translation>&amp;Salir</translation>
    </message>
    <message>
        <source>&amp;View</source>
        <translation>&amp;Ver</translation>
    </message>
    <message>
        <source>&amp;Centre on screen</source>
        <translation>&amp;Centrar en la pantalla</translation>
    </message>
    <message>
        <source>&amp;Centre on screen (unavailable on this desktop)</source>
        <translation>&amp;Centrar en la pantalla (no disponible en este escritorio)</translation>
    </message>
    <message>
        <source>This desktop does not let an application place its own window, and KDE&apos;s window manager could not be reached.</source>
        <translation>Este escritorio no permite que una aplicación coloque su propia ventana, y no se pudo contactar con el gestor de ventanas de KDE.</translation>
    </message>
    <message>
        <source>Show &amp;hidden projects</source>
        <translation>Mostrar los proyectos &amp;ocultos</translation>
    </message>
    <message>
        <source>What&apos;s using a &amp;port...</source>
        <translation>Ver qué programa usa un &amp;puerto...</translation>
    </message>
    <message>
        <source>&amp;Settings</source>
        <translation>A&amp;justes</translation>
    </message>
    <message>
        <source>&amp;Theme</source>
        <translation>&amp;Tema</translation>
    </message>
    <message>
        <source>&amp;Follow system</source>
        <translation>&amp;Según el sistema</translation>
    </message>
    <message>
        <source>&amp;Import a theme...</source>
        <translation>&amp;Importar un tema...</translation>
    </message>
    <message>
        <source>&amp;Save this theme as a file...</source>
        <translation>&amp;Guardar este tema en un archivo...</translation>
    </message>
    <message>
        <source>&amp;Remove a theme</source>
        <translation>&amp;Quitar un tema</translation>
    </message>
    <message>
        <source>&amp;How to make a theme</source>
        <translation>&amp;Cómo hacer un tema</translation>
    </message>
    <message>
        <source>&amp;Back to %1</source>
        <translation>&amp;Volver a %1</translation>
    </message>
    <message>
        <source>Te&amp;xt size</source>
        <translation>Tamaño del te&amp;xto</translation>
    </message>
    <message>
        <source>%1 %</source>
        <translation>%1 %</translation>
    </message>
    <message>
        <source>&amp;Preferences...</source>
        <translation>&amp;Preferencias...</translation>
    </message>
    <message>
        <source>Check for &amp;updates</source>
        <translation>&amp;Buscar actualizaciones</translation>
    </message>
    <message>
        <source>The theme could not be saved: %1</source>
        <translation>No se pudo guardar el tema: %1</translation>
    </message>
    <message>
        <source>The theme was saved, but may not survive a crash: %1</source>
        <translation>El tema se guardó, pero podría perderse si el equipo falla: %1</translation>
    </message>
    <message>
        <source>The theme action failed: %1</source>
        <translation>Falló la acción con el tema: %1</translation>
    </message>
    <message>
        <source>The theme “%1” is now in use. Ctrl+Shift+T goes back to %2.</source>
        <translation>Ahora se usa el tema «%1». Ctrl+Mayús+T vuelve a %2.</translation>
    </message>
    <message>
        <source>Its file was saved, but may not survive a crash: %1</source>
        <translation>Su archivo se guardó, pero podría perderse si el equipo falla: %1</translation>
    </message>
    <message>
        <source>“%1” was removed.</source>
        <translation>Se quitó «%1».</translation>
    </message>
    <message>
        <source>Theme saved to %1, but may not survive a crash: %2</source>
        <translation>El tema se guardó en %1, pero podría perderse si el equipo falla: %2</translation>
    </message>
    <message>
        <source>Theme saved to %1</source>
        <translation>El tema se guardó en %1</translation>
    </message>
    <message>
        <source>Import a theme</source>
        <translation>Importar un tema</translation>
    </message>
    <message>
        <source>Themes (*.json)</source>
        <translation>Temas (*.json)</translation>
    </message>
    <message>
        <source>Save this theme as a file</source>
        <translation>Guardar este tema en un archivo</translation>
    </message>
    <message>
        <source>Settings are not available yet.</source>
        <translation>Los ajustes aún no están disponibles.</translation>
    </message>
    <message>
        <source>Export profile</source>
        <translation>Exportar perfil</translation>
    </message>
    <message>
        <source>Profiles (*.json)</source>
        <translation>Perfiles (*.json)</translation>
    </message>
    <message>
        <source>Replace file?</source>
        <translation>¿Reemplazar el archivo?</translation>
    </message>
    <message>
        <source>%1 already exists.

Replace it?</source>
        <translation>%1 ya existe.

¿Reemplazarlo?</translation>
    </message>
    <message>
        <source>Import profile</source>
        <translation>Importar perfil</translation>
    </message>
    <message>
        <source>Profile saved to %1, but may not survive a crash: %2</source>
        <translation>El perfil se guardó en %1, pero podría perderse si el equipo falla: %2</translation>
    </message>
    <message>
        <source>Profile not saved: %1</source>
        <translation>No se guardó el perfil: %1</translation>
    </message>
    <message>
        <source>Profile saved to %1</source>
        <translation>El perfil se guardó en %1</translation>
    </message>
    <message>
        <source>This profile also holds preferences: theme, text size, language, refresh interval, log size, error words, shortcuts and update checks. Use them instead of yours?</source>
        <translation>Este perfil también contiene preferencias: tema, tamaño del texto, idioma, intervalo de actualización, tamaño del registro, palabras de error, atajos y búsqueda de actualizaciones. ¿Usarlas en lugar de las actuales?</translation>
    </message>
    <message>
        <source>This server was not started here. Continue?</source>
        <translation>Este servidor no se inició desde aquí. ¿Continuar?</translation>
    </message>
    <message>
        <source>This is the project&apos;s own service</source>
        <translation>Este es el servicio propio del proyecto</translation>
    </message>
    <message>
        <source>This is the project&apos;s own service. Continue?</source>
        <translation>Este es el servicio propio del proyecto. ¿Continuar?</translation>
    </message>
    <message>
        <source>%1 is running as its systemd service.

Service:
%2

Program:
%3

Running as uid:
%4

Command:
%5

Started:
%6</source>
        <translation>%1 está en marcha como su propio servicio de systemd.

Servicio:
%2

Programa:
%3

En marcha con el uid:
%4

Comando:
%5

Inicio:
%6</translation>
    </message>
    <message numerus="yes">
        <source>Listed %1 of %2 projects</source>
        <translation>
            <numerusform>En la lista: %1 de %2 proyecto</numerusform>
            <numerusform>En la lista: %1 de %2 proyectos</numerusform>
        </translation>
    </message>
    <message>
        <source>The profile&apos;s preferences and scan folders were not applied.</source>
        <translation>No se aplicaron las preferencias ni las carpetas de búsqueda del perfil.</translation>
    </message>
    <message>
        <source>Profile not loaded: %1</source>
        <translation>No se cargó el perfil: %1</translation>
    </message>
    <message>
        <source>The profile&apos;s preferences and folders could not be applied: an internal error, recorded in the log</source>
        <translation>No se pudieron aplicar las preferencias ni las carpetas del perfil: error interno, anotado en el registro</translation>
    </message>
    <message>
        <source>Use the profile&apos;s preferences?</source>
        <translation>¿Usar las preferencias del perfil?</translation>
    </message>
    <message>
        <source>Filter…</source>
        <translation>Filtrar…</translation>
    </message>
    <message>
        <source>Filter projects by name</source>
        <translation>Filtrar proyectos por nombre</translation>
    </message>
    <message>
        <source>Stop &amp;all</source>
        <translation>Detener &amp;todo</translation>
    </message>
    <message>
        <source>Stop all running servers</source>
        <translation>Detener todos los servidores en marcha</translation>
    </message>
    <message>
        <source>No notifications.</source>
        <translation>No hay notificaciones.</translation>
    </message>
    <message>
        <source>Notifications</source>
        <translation>Notificaciones</translation>
    </message>
    <message>
        <source>Dismiss</source>
        <translation>Descartar</translation>
    </message>
    <message>
        <source>Dismiss message</source>
        <translation>Descartar el mensaje</translation>
    </message>
    <message>
        <source>What&apos;s &amp;new</source>
        <translation>&amp;Novedades</translation>
    </message>
    <message>
        <source>What&apos;s new in the update</source>
        <translation>Novedades de la actualización</translation>
    </message>
    <message>
        <source>Local Web Server Manager %1</source>
        <translation>Local Web Server Manager %1</translation>
    </message>
    <message numerus="yes">
        <source>%1 (+%2 more)</source>
        <translation>
            <numerusform>%1 (y %2 más)</numerusform>
            <numerusform>%1 (y %2 más)</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 started</source>
        <translation>%1 iniciado</translation>
    </message>
    <message>
        <source>%1 stopped</source>
        <translation>%1 detenido</translation>
    </message>
    <message>
        <source>%1 restarted</source>
        <translation>%1 reiniciado</translation>
    </message>
    <message>
        <source>%1: action finished</source>
        <translation>%1: acción terminada</translation>
    </message>
    <message>
        <source>No update is ready to install.</source>
        <translation>No hay ninguna actualización lista para instalar.</translation>
    </message>
    <message>
        <source>Couldn&apos;t read GitHub&apos;s reply.</source>
        <translation>No se pudo leer la respuesta de GitHub.</translation>
    </message>
    <message>
        <source>Couldn&apos;t reach GitHub to check for updates.</source>
        <translation>No se pudo conectar con GitHub para buscar actualizaciones.</translation>
    </message>
    <message>
        <source>Version %1 is available.</source>
        <translation>La versión %1 está disponible.</translation>
    </message>
    <message>
        <source>The skipped version could not be saved: %1</source>
        <translation>No se pudo guardar la versión omitida: %1</translation>
    </message>
    <message>
        <source>The skipped version was saved, but may not survive a crash: %1</source>
        <translation>La versión omitida se guardó, pero podría perderse si el equipo falla: %1</translation>
    </message>
    <message>
        <source>The Update window&apos;s size could not be saved: %1</source>
        <translation>No se pudo guardar el tamaño de la ventana Actualización: %1</translation>
    </message>
    <message>
        <source>The Update window&apos;s size was saved, but may not survive a crash: %1</source>
        <translation>El tamaño de la ventana Actualización se guardó, pero podría perderse si el equipo falla: %1</translation>
    </message>
    <message>
        <source>The update is installed. The app is about to reopen.</source>
        <translation>La actualización está instalada. La aplicación está a punto de volver a abrirse.</translation>
    </message>
    <message>
        <source>The update is installed. The app uses it the next time it starts.</source>
        <translation>La actualización está instalada. Se usará la próxima vez que se abra la aplicación.</translation>
    </message>
    <message>
        <source>Update installed</source>
        <translation>Actualización instalada</translation>
    </message>
    <message>
        <source>The update is installed, but the app may not reopen by itself. It will close now. Open Local Web Server Manager again to use the new version.</source>
        <translation>La actualización está instalada, pero puede que la aplicación no vuelva a abrirse sola. Ahora se cerrará. Para usar la versión nueva, hay que abrir Local Web Server Manager de nuevo.</translation>
    </message>
    <message>
        <source>This will execute:
%1

with arguments:
%2</source>
        <translation>Se ejecutará:
%1

con los argumentos:
%2</translation>
    </message>
    <message>
        <source>

which runs, from the project&apos;s own files:
%3</source>
        <translation>

que ejecuta, de los archivos del propio proyecto:
%3</translation>
    </message>
    <message>
        <source>

It will use the port you chose, %4.</source>
        <translation>

Usará el puerto elegido, %4.</translation>
    </message>
    <message>
        <source>

Docker also reads these files of the project:
%5</source>
        <translation>

Docker también lee estos archivos del proyecto:
%5</translation>
    </message>
    <message>
        <source>

Project:
%6

in the folder:
%7</source>
        <translation>

Proyecto:
%6

en la carpeta:
%7</translation>
    </message>
    <message>
        <source>

Docker will do what these files say. That can include downloading programs, building the project&apos;s Dockerfile, and giving containers access to your files. The app asks again if one of the files listed here changes. It does not check the Dockerfile, the downloaded images, or other files these ones point to.</source>
        <translation>

Docker hará lo que digan estos archivos. Eso puede incluir descargar programas, construir el Dockerfile del proyecto y dar a los contenedores acceso a los archivos personales. La aplicación vuelve a preguntar si cambia alguno de los archivos de esta lista. No comprueba el Dockerfile, las imágenes descargadas ni otros archivos a los que estos hagan referencia.</translation>
    </message>
    <message>
        <source>

The app asks again if what is shown here changes, or what the files named here say. It cannot know every file that a program reads.</source>
        <translation>

La aplicación vuelve a preguntar si cambia lo que se muestra aquí o el contenido de los archivos que se nombran. No puede conocer todos los archivos que lee un programa.</translation>
    </message>
    <message>
        <source>What this project runs has changed since you last said yes.</source>
        <translation>Lo que ejecuta este proyecto ha cambiado desde la última vez que se aceptó.</translation>
    </message>
    <message>
        <source>This project needs your yes before the app runs it.</source>
        <translation>Hay que aceptar este proyecto antes de que la aplicación lo ejecute.</translation>
    </message>
    <message>
        <source>Run this launcher?</source>
        <translation>¿Ejecutar este lanzador?</translation>
    </message>
    <message>
        <source>&amp;Yes</source>
        <translation>&amp;Sí</translation>
    </message>
    <message>
        <source>&amp;No</source>
        <translation>&amp;No</translation>
    </message>
    <message>
        <source>Stop all?</source>
        <translation>¿Detener todo?</translation>
    </message>
    <message>
        <source>This stops:
%1</source>
        <translation>Se detendrá:
%1</translation>
    </message>
    <message>
        <source>

These keep running, because this app does not run them itself; use each one&apos;s own Stop:
%1</source>
        <translation>

Estos siguen en marcha, porque no los ejecuta esta aplicación; cada uno se detiene con su propio botón Detener:
%1</translation>
    </message>
    <message>
        <source>Start last session&apos;s servers?</source>
        <translation>¿Iniciar los servidores de la última sesión?</translation>
    </message>
    <message>
        <source>These were running when the app last closed:
%1

The app cannot tell whether a project with no port number is still running.

Start them again?</source>
        <translation>Estos estaban en marcha cuando se cerró la aplicación:
%1

La aplicación no puede saber si un proyecto sin número de puerto sigue en marcha.

¿Iniciarlos de nuevo?</translation>
    </message>
    <message>
        <source>These were running when the app last closed, and are stopped now:
%1

Start them again?</source>
        <translation>Estos estaban en marcha cuando se cerró la aplicación, y ahora están detenidos:
%1

¿Iniciarlos de nuevo?</translation>
    </message>
    <message>
        <source>Start this app when you log in?</source>
        <translation>¿Iniciar esta aplicación al abrir la sesión?</translation>
    </message>
    <message>
        <source>%1 can start when you log in only if this app starts too, and that is turned off.

Start this app each time you log in, waiting in the tray?</source>
        <translation>%1 solo puede iniciarse al abrir la sesión si esta aplicación también se inicia, y eso está desactivado.

¿Iniciar esta aplicación cada vez que abra la sesión, en espera en la bandeja?</translation>
    </message>
    <message>
        <source>%1 was not started: there is no launcher to show you</source>
        <translation>%1 no se inició: no hay ningún lanzador que mostrar</translation>
    </message>
    <message>
        <source>%1 was not restarted</source>
        <translation>%1 no se reinició</translation>
    </message>
    <message>
        <source>%1 was not started</source>
        <translation>%1 no se inició</translation>
    </message>
    <message>
        <source>(not a service)</source>
        <translation>(no es un servicio)</translation>
    </message>
    <message>
        <source>%1&apos;s socket is held by a server this manager did not start.

Service:
%2

Program:
%3

Running as uid:
%4

Command:
%5

Started:
%6</source>
        <translation>El socket de %1 lo ocupa un servidor que no se inició desde esta aplicación.

Servicio:
%2

Programa:
%3

En marcha con el uid:
%4

Comando:
%5

Inicio:
%6</translation>
    </message>
    <message>
        <source>%1&apos;s port is held by a server this manager did not start.

Service:
%2

Program:
%3

Running as uid:
%4

Command:
%5

Started:
%6</source>
        <translation>El puerto de %1 lo ocupa un servidor que no se inició desde esta aplicación.

Servicio:
%2

Programa:
%3

En marcha con el uid:
%4

Comando:
%5

Inicio:
%6</translation>
    </message>
    <message>
        <source>This server was not started here</source>
        <translation>Este servidor no se inició desde aquí</translation>
    </message>
    <message>
        <source>Stop a server started elsewhere</source>
        <translation>Detener un servidor iniciado fuera de la aplicación</translation>
    </message>
    <message>
        <source>PID</source>
        <translation>PID</translation>
    </message>
    <message>
        <source>Started</source>
        <translation>Inicio</translation>
    </message>
    <message>
        <source>Program</source>
        <translation>Programa</translation>
    </message>
    <message>
        <source>Command</source>
        <translation>Comando</translation>
    </message>
    <message>
        <source>Processes that will be stopped</source>
        <translation>Procesos que se detendrán</translation>
    </message>
    <message>
        <source>Stop them</source>
        <translation>Detenerlos</translation>
    </message>
    <message>
        <source>The server for %1 changed while you were deciding — nothing was stopped; look at its details again</source>
        <translation>El servidor de %1 cambió mientras se esperaba la respuesta. No se detuvo nada; conviene volver a mirar sus detalles</translation>
    </message>
    <message>
        <source>cannot stop %1: %2</source>
        <translation>no se puede detener %1: %2</translation>
    </message>
    <message>
        <source>The server for %1 changed while you were deciding — nothing was restarted; look at its details again</source>
        <translation>El servidor de %1 cambió mientras se esperaba la respuesta. No se reinició nada; conviene volver a mirar sus detalles</translation>
    </message>
    <message>
        <source>%1 is running but not listening on one port this app can open; nothing was opened</source>
        <translation>%1 está en marcha, pero no escucha en un único puerto que esta aplicación pueda abrir; no se abrió nada</translation>
    </message>
    <message>
        <source>%1 has no port to open</source>
        <translation>%1 no tiene ningún puerto que abrir</translation>
    </message>
    <message>
        <source>%1 changed before its page could open — nothing was opened; try again</source>
        <translation>%1 cambió antes de que se abriera su página. No se abrió nada; se puede volver a intentar</translation>
    </message>
    <message>
        <source>%1 changed while you were deciding — nothing was opened; try again</source>
        <translation>%1 cambió mientras se esperaba la respuesta. No se abrió nada; se puede volver a intentar</translation>
    </message>
    <message>
        <source>%1&apos;s browser is installed but its desktop entry could not be read - opening in the default</source>
        <translation>El navegador de %1 está instalado, pero no se pudo leer su entrada de escritorio; se abre en el predeterminado</translation>
    </message>
    <message>
        <source>%1&apos;s browser was not found, but the browser list was cut short - opening in the default</source>
        <translation>No se encontró el navegador de %1, pero la lista de navegadores quedó incompleta; se abre en el predeterminado</translation>
    </message>
    <message>
        <source>%1&apos;s chosen browser is not installed - opening in the default</source>
        <translation>El navegador elegido para %1 no está instalado; se abre en el predeterminado</translation>
    </message>
    <message>
        <source>Could not open a browser for %1</source>
        <translation>No se pudo abrir un navegador para %1</translation>
    </message>
    <message>
        <source>%1 is hidden</source>
        <translation>%1 está oculto</translation>
    </message>
    <message>
        <source>%1 is shown again</source>
        <translation>%1 se muestra de nuevo</translation>
    </message>
    <message>
        <source>%1: the site is now checked every 10 seconds</source>
        <translation>%1: ahora el sitio se comprueba cada 10 segundos</translation>
    </message>
    <message>
        <source>%1: the site is not checked</source>
        <translation>%1: el sitio no se comprueba</translation>
    </message>
    <message>
        <source>%1 will not start when you log in</source>
        <translation>%1 no se iniciará al abrir la sesión</translation>
    </message>
    <message>
        <source>%1 will start when you log in, if this app does</source>
        <translation>%1 se iniciará al abrir la sesión, si esta aplicación también se inicia</translation>
    </message>
    <message>
        <source>%1 will start when you log in</source>
        <translation>%1 se iniciará al abrir la sesión</translation>
    </message>
    <message>
        <source>%1 cannot start when you log in: your answer could not be saved (%2)</source>
        <translation>%1 no se puede iniciar al abrir la sesión: no se pudo guardar la respuesta (%2)</translation>
    </message>
    <message>
        <source>A page starts with / and has no spaces</source>
        <translation>Una página empieza por / y no tiene espacios</translation>
    </message>
    <message>
        <source>%1 checks %2</source>
        <translation>%1 comprueba %2</translation>
    </message>
    <message>
        <source>A port is a whole number from %1 to %2</source>
        <translation>Un puerto es un número entero de %1 a %2</translation>
    </message>
    <message>
        <source>%1 uses its detected port from its next start</source>
        <translation>%1 usará su puerto detectado la próxima vez que se inicie</translation>
    </message>
    <message>
        <source>%1 uses port %2 from its next start</source>
        <translation>%1 usará el puerto %2 la próxima vez que se inicie</translation>
    </message>
    <message>
        <source>Port for %1, from %2 to %3. Leave it empty to use the port the project&apos;s own files give:</source>
        <translation>Puerto de %1, de %2 a %3. Si se deja vacío, se usa el puerto que indican los archivos del proyecto:</translation>
    </message>
    <message>
        <source>Change port</source>
        <translation>Cambiar el puerto</translation>
    </message>
    <message>
        <source>A socket path starts with / and is at most %1 bytes</source>
        <translation>La ruta de un socket empieza por / y tiene como máximo %1 bytes</translation>
    </message>
    <message>
        <source>%1 is tracked by its port again</source>
        <translation>%1 se vuelve a seguir por su puerto</translation>
    </message>
    <message>
        <source>%1 is tracked by its socket %2 from the next poll</source>
        <translation>%1 se seguirá por su socket %2 desde la próxima comprobación</translation>
    </message>
    <message>
        <source>Unix socket</source>
        <translation>Socket Unix</translation>
    </message>
    <message>
        <source>Full path of the unix socket %1 listens on, such as
/run/user/1000/site.sock. Leave it empty to use the port:</source>
        <translation>Ruta completa del socket Unix en el que escucha %1, por ejemplo
/run/user/1000/site.sock. Si se deja vacía, se usa el puerto:</translation>
    </message>
    <message>
        <source>%1 uses its detected command from its next start</source>
        <translation>%1 usará su comando detectado la próxima vez que se inicie</translation>
    </message>
    <message>
        <source>%1 uses your command from its next start</source>
        <translation>%1 usará el comando propio la próxima vez que se inicie</translation>
    </message>
    <message>
        <source>%1 will not run its new command when you log in until you press Start and say yes to it</source>
        <translation>%1 no ejecutará su comando nuevo al abrir la sesión hasta que se pulse Iniciar y se acepte</translation>
    </message>
    <message>
        <source>Nothing on this desktop could open %1</source>
        <translation>Nada en este escritorio pudo abrir %1</translation>
    </message>
    <message>
        <source>%1: nothing was opened — %2</source>
        <translation>%1: no se abrió nada; %2</translation>
    </message>
    <message>
        <source>%1: that menu entry has changed; open the menu again</source>
        <translation>%1: esa entrada del menú ha cambiado; hay que volver a abrir el menú</translation>
    </message>
    <message>
        <source>%1 was not run</source>
        <translation>%1 no se ejecutó</translation>
    </message>
    <message>
        <source>%1 will ask again after the app restarts: your answer could not be saved (%2)</source>
        <translation>%1 volverá a preguntar cuando se abra de nuevo la aplicación: no se pudo guardar la respuesta (%2)</translation>
    </message>
    <message>
        <source>This will run:
%1

Project:
%2

in the folder:
%3

The app asks when a command is new or has changed, and when one of the project&apos;s files that the app knows it runs has changed. It cannot know every file that a program reads.</source>
        <translation>Se ejecutará:
%1

Proyecto:
%2

en la carpeta:
%3

La aplicación pregunta cuando un comando es nuevo o ha cambiado, y cuando ha cambiado alguno de los archivos del proyecto que sabe que ejecuta. No puede conocer todos los archivos que lee un programa.</translation>
    </message>
    <message>
        <source>Run this command?</source>
        <translation>¿Ejecutar este comando?</translation>
    </message>
    <message>
        <source>This command needs your yes before the app runs it.</source>
        <translation>Hay que aceptar este comando antes de que la aplicación lo ejecute.</translation>
    </message>
    <message>
        <source>&amp;Run</source>
        <translation>&amp;Ejecutar</translation>
    </message>
    <message>
        <source>&amp;Cancel</source>
        <translation>&amp;Cancelar</translation>
    </message>
    <message numerus="yes">
        <source>%1 was stopped after %2 seconds</source>
        <translation>
            <numerusform>%1 se detuvo después de %2 segundo</numerusform>
            <numerusform>%1 se detuvo después de %2 segundos</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 finished</source>
        <translation>%1 ha terminado</translation>
    </message>
    <message>
        <source>%1 failed (exit %2)</source>
        <translation>%1 falló (código de salida %2)</translation>
    </message>
    <message>
        <source>Custom actions for %1 saved</source>
        <translation>Se guardaron las acciones personalizadas de %1</translation>
    </message>
    <message>
        <source>Health check</source>
        <translation>Comprobación del sitio</translation>
    </message>
    <message>
        <source>Page to ask %1 for, such as /health:</source>
        <translation>Página que se pedirá a %1, por ejemplo /health:</translation>
    </message>
    <message>
        <source>%1 may still start without asking: its folder does not answer, so the app cannot tell. Try again when it does.</source>
        <translation>%1 aún podría iniciarse sin preguntar: su carpeta no responde, así que la aplicación no puede saberlo. Se puede volver a intentar cuando responda.</translation>
    </message>
    <message>
        <source>%1 will ask before it starts again only until the app closes: the change could not be saved (%2)</source>
        <translation>%1 preguntará antes de iniciarse de nuevo solo hasta que se cierre la aplicación: no se pudo guardar el cambio (%2)</translation>
    </message>
    <message>
        <source>%1 will ask before it starts again</source>
        <translation>%1 preguntará antes de iniciarse de nuevo</translation>
    </message>
    <message>
        <source>%1 opens in %2</source>
        <translation>%1 se abre en %2</translation>
    </message>
    <message>
        <source>%1 opens in the default browser</source>
        <translation>%1 se abre en el navegador predeterminado</translation>
    </message>
    <message>
        <source>Rescan</source>
        <translation>Volver a buscar</translation>
    </message>
    <message>
        <source>Rescan gave up: a folder it reads stopped answering, perhaps a network drive. Try again once it is back.</source>
        <translation>La búsqueda se interrumpió: una carpeta dejó de responder, quizá una unidad de red. Se puede repetir cuando vuelva a estar disponible.</translation>
    </message>
    <message>
        <source>Profile not loaded: a project folder stopped answering, perhaps a network drive. Try again once it is back.</source>
        <translation>No se cargó el perfil: una carpeta de proyecto dejó de responder, quizá una unidad de red. Se puede repetir cuando vuelva a estar disponible.</translation>
    </message>
    <message>
        <source>Rescan failed: %1</source>
        <translation>Falló la búsqueda de proyectos: %1</translation>
    </message>
    <message>
        <source>Nothing saved. Press Rescan, or restart, to choose again.</source>
        <translation>No se guardó nada. Para elegir de nuevo, pulsar Volver a buscar o volver a abrir la aplicación.</translation>
    </message>
    <message>
        <source>%1 — saved, but may not survive a crash: %2</source>
        <translation>%1 — se guardó, pero podría perderse si el equipo falla: %2</translation>
    </message>
    <message>
        <source>%1 — not saved: %2</source>
        <translation>%1 — no se guardó: %2</translation>
    </message>
    <message>
        <source>The project list was changed outside the app since it was read; that version is kept as %1</source>
        <translation>La lista de proyectos se cambió fuera de la aplicación después de leerla; esa versión se conserva como %1</translation>
    </message>
    <message>
        <source>A maximised window fills the screen. Restore it to centre it.</source>
        <translation>Una ventana maximizada ocupa toda la pantalla. Para centrarla, hay que restaurarla.</translation>
    </message>
    <message>
        <source>This desktop would not let the window be moved.</source>
        <translation>Este escritorio no permitió mover la ventana.</translation>
    </message>
    <message>
        <source>Whether the tray notice was shown could not be saved: %1</source>
        <translation>No se pudo guardar si ya se mostró el aviso de la bandeja: %1</translation>
    </message>
    <message>
        <source>Whether the tray notice was shown was saved, but may not survive a crash: %1</source>
        <translation>Se guardó que ya se mostró el aviso de la bandeja, pero podría perderse si el equipo falla: %1</translation>
    </message>
    <message>
        <source>Auto</source>
        <translation>Auto</translation>
    </message>
    <message>
        <source>running</source>
        <translation>en marcha</translation>
    </message>
    <message>
        <source>stopped</source>
        <translation>detenido</translation>
    </message>
    <message>
        <source>unknown</source>
        <translation>desconocido</translation>
    </message>
    <message>
        <source>starting</source>
        <translation>iniciando</translation>
    </message>
    <message>
        <source>stopping</source>
        <translation>deteniendo</translation>
    </message>
    <message>
        <source>running (wrong port)</source>
        <translation>en marcha (otro puerto)</translation>
    </message>
    <message>
        <source>running (foreign)</source>
        <translation>en marcha (ajeno)</translation>
    </message>
    <message>
        <source>port blocked</source>
        <translation>puerto ocupado</translation>
    </message>
    <message>
        <source>failed</source>
        <translation>con error</translation>
    </message>
    <message>
        <source>starting (slow — %1s)</source>
        <translation>iniciando (lento: %1 s)</translation>
    </message>
    <message>
        <source>starting (%1s of about %2s)</source>
        <translation>iniciando (%1 s de unos %2 s)</translation>
    </message>
    <message>
        <source>starting (%1s)</source>
        <translation>iniciando (%1 s)</translation>
    </message>
    <message>
        <source>%1s</source>
        <translation>%1 s</translation>
    </message>
    <message>
        <source>slow — %1s</source>
        <translation>lento: %1 s</translation>
    </message>
    <message>
        <source>%1s of about %2s</source>
        <translation>%1 s de unos %2 s</translation>
    </message>
    <message>
        <source>starting (slow)</source>
        <translation>iniciando (lento)</translation>
    </message>
    <message numerus="yes">
        <source>starting, usually about %1 seconds</source>
        <translation>
            <numerusform>iniciando, suele tardar %1 segundo</numerusform>
            <numerusform>iniciando, suele tardar unos %1 segundos</numerusform>
        </translation>
    </message>
    <message>
        <source>no port</source>
        <translation>sin puerto</translation>
    </message>
    <message>
        <source>port %1</source>
        <translation>puerto %1</translation>
    </message>
    <message>
        <source>socket %1</source>
        <translation>socket %1</translation>
    </message>
    <message>
        <source>(files: %1)</source>
        <translation>(archivos: %1)</translation>
    </message>
    <message>
        <source>(confirmed)</source>
        <translation>(confirmado)</translation>
    </message>
    <message>
        <source>(sources differ)</source>
        <translation>(no coinciden)</translation>
    </message>
    <message>
        <source>(detected)</source>
        <translation>(detectado)</translation>
    </message>
    <message>
        <source>no response</source>
        <translation>sin respuesta</translation>
    </message>
    <message>
        <source>HTTP %1</source>
        <translation>HTTP %1</translation>
    </message>
    <message>
        <source>%1 MB</source>
        <translation>%1 MB</translation>
    </message>
    <message>
        <source>%1 GB</source>
        <translation>%1 GB</translation>
    </message>
    <message>
        <source>CPU %1%</source>
        <translation>CPU %1 %</translation>
    </message>
    <message>
        <source>%1 · %2</source>
        <translation>%1 · %2</translation>
    </message>
    <message>
        <source>not found</source>
        <translation>no encontrado</translation>
    </message>
    <message>
        <source>OK</source>
        <translation>OK</translation>
    </message>
    <message>
        <source>redirects</source>
        <translation>redirige</translation>
    </message>
    <message>
        <source>refused</source>
        <translation>rechazado</translation>
    </message>
    <message>
        <source>server error</source>
        <translation>error del servidor</translation>
    </message>
    <message>
        <source>an explicit port setting</source>
        <translation>un ajuste de puerto explícito</translation>
    </message>
    <message>
        <source>a port assignment</source>
        <translation>una asignación de puerto</translation>
    </message>
    <message>
        <source>a framework default</source>
        <translation>un valor predeterminado del framework</translation>
    </message>
    <message>
        <source>a PORT setting in an env file</source>
        <translation>un ajuste PORT en un archivo env</translation>
    </message>
    <message>
        <source>a docker-compose port mapping</source>
        <translation>una asignación de puertos de docker-compose</translation>
    </message>
    <message>
        <source>a local address in the README</source>
        <translation>una dirección local en el README</translation>
    </message>
    <message>
        <source>Serves on the socket %1.</source>
        <translation>Atiende en el socket %1.</translation>
    </message>
    <message>
        <source>You set this port.</source>
        <translation>Este puerto se eligió a mano.</translation>
    </message>
    <message>
        <source>Last seen running on port %1.</source>
        <translation>Visto en marcha por última vez en el puerto %1.</translation>
    </message>
    <message>
        <source>Seen running on this port.</source>
        <translation>Visto en marcha en este puerto.</translation>
    </message>
    <message>
        <source>Detected port %1 is from %2 (%3).</source>
        <translation>El puerto detectado, %1, viene de %2 (%3).</translation>
    </message>
    <message>
        <source>From %1 (%2).</source>
        <translation>Viene de %1 (%2).</translation>
    </message>
    <message>
        <source>%1 says %2.</source>
        <translation>Según %1, es %2.</translation>
    </message>
    <message>
        <source>The site gave no HTTP answer to %1.</source>
        <translation>El sitio no dio respuesta HTTP a %1.</translation>
    </message>
    <message>
        <source>The site answered HTTP %1 to %2.</source>
        <translation>El sitio respondió HTTP %1 a %2.</translation>
    </message>
    <message>
        <source>The site answered HTTP %1 (%2) to %3.</source>
        <translation>El sitio respondió HTTP %1 (%2) a %3.</translation>
    </message>
    <message>
        <source>%1 (hidden)</source>
        <translation>%1 (oculto)</translation>
    </message>
    <message>
        <source>View output</source>
        <translation>Ver la salida</translation>
    </message>
    <message>
        <source>View the output of %1</source>
        <translation>Ver la salida de %1</translation>
    </message>
    <message>
        <source>Change port…</source>
        <translation>Cambiar el puerto…</translation>
    </message>
    <message>
        <source>Change the port of %1</source>
        <translation>Cambiar el puerto de %1</translation>
    </message>
    <message>
        <source>Default browser</source>
        <translation>Navegador predeterminado</translation>
    </message>
    <message>
        <source>Start</source>
        <translation>Iniciar</translation>
    </message>
    <message>
        <source>Stop</source>
        <translation>Detener</translation>
    </message>
    <message>
        <source>Restart</source>
        <translation>Reiniciar</translation>
    </message>
    <message>
        <source>Open</source>
        <translation>Abrir</translation>
    </message>
    <message>
        <source>%1 is running as its systemd service. You will be shown what is holding the socket before anything happens.</source>
        <translation>%1 está en marcha como su propio servicio de systemd. Antes de hacer nada, se mostrará qué ocupa el socket.</translation>
    </message>
    <message>
        <source>%1 is running as its systemd service. You will be shown what is holding the port before anything happens.</source>
        <translation>%1 está en marcha como su propio servicio de systemd. Antes de hacer nada, se mostrará qué ocupa el puerto.</translation>
    </message>
    <message>
        <source>%1 is running, but this manager did not start it. You will be shown what is holding the socket before anything happens.</source>
        <translation>%1 está en marcha, pero no se inició desde esta aplicación. Antes de hacer nada, se mostrará qué ocupa el socket.</translation>
    </message>
    <message>
        <source>%1 is running, but this manager did not start it. You will be shown what is holding the port before anything happens.</source>
        <translation>%1 está en marcha, pero no se inició desde esta aplicación. Antes de hacer nada, se mostrará qué ocupa el puerto.</translation>
    </message>
    <message>
        <source>This manager started %1, but cannot confirm it is what holds the port. You will be shown what holds it before anything opens.</source>
        <translation>%1 se inició desde esta aplicación, pero no se puede confirmar que sea lo que ocupa el puerto. Antes de abrir nada, se mostrará qué lo ocupa.</translation>
    </message>
    <message>
        <source>This project serves on a unix socket, which a browser cannot open</source>
        <translation>Este proyecto atiende en un socket Unix, que un navegador no puede abrir</translation>
    </message>
    <message>
        <source>Start %1</source>
        <translation>Iniciar %1</translation>
    </message>
    <message>
        <source>Stop %1</source>
        <translation>Detener %1</translation>
    </message>
    <message>
        <source>Restart %1</source>
        <translation>Reiniciar %1</translation>
    </message>
    <message>
        <source>Open %1 in a browser</source>
        <translation>Abrir %1 en un navegador</translation>
    </message>
    <message>
        <source>&amp;Show this project</source>
        <translation>&amp;Mostrar este proyecto</translation>
    </message>
    <message>
        <source>&amp;Hide this project</source>
        <translation>&amp;Ocultar este proyecto</translation>
    </message>
    <message>
        <source>Ask &amp;before starting again</source>
        <translation>Preguntar antes de iniciar de &amp;nuevo</translation>
    </message>
    <message>
        <source>Check that the site &amp;answers</source>
        <translation>Comprobar que el sitio &amp;responde</translation>
    </message>
    <message>
        <source>Start when I &amp;log in</source>
        <translation>Iniciar al abrir la &amp;sesión</translation>
    </message>
    <message>
        <source>Change the page it &amp;checks…</source>
        <translation>Cambiar la página que se compr&amp;ueba…</translation>
    </message>
    <message>
        <source>Change the &amp;port…</source>
        <translation>Cambiar el &amp;puerto…</translation>
    </message>
    <message>
        <source>&amp;Unix socket…</source>
        <translation>Socket Uni&amp;x…</translation>
    </message>
    <message>
        <source>Start co&amp;mmand…</source>
        <translation>&amp;Comando de inicio…</translation>
    </message>
    <message>
        <source>Custom ac&amp;tions…</source>
        <translation>&amp;Acciones personalizadas…</translation>
    </message>
    <message>
        <source>View &amp;output</source>
        <translation>&amp;Ver la salida</translation>
    </message>
    <message>
        <source>Browser for %1</source>
        <translation>Navegador para %1</translation>
    </message>
    <message>
        <source>%1, %3, named %2</source>
        <translation>%1, %3, con el nombre %2</translation>
    </message>
    <message>
        <source>&amp;Show window</source>
        <translation>&amp;Mostrar la ventana</translation>
    </message>
    <message>
        <source>&amp;Hide window</source>
        <translation>&amp;Ocultar la ventana</translation>
    </message>
    <message>
        <source>Stop &amp;all servers...</source>
        <translation>Detener &amp;todos los servidores...</translation>
    </message>
    <message>
        <source>Still running in the tray</source>
        <translation>Sigue en marcha en la bandeja</translation>
    </message>
    <message>
        <source>Local Web Server Manager keeps watching your projects. Click its tray icon to bring the window back, or choose Quit from the icon&apos;s menu to close it.</source>
        <translation>Local Web Server Manager sigue vigilando los proyectos. Un clic en su icono de la bandeja vuelve a mostrar la ventana; para cerrarlo, elegir Salir en el menú del icono.</translation>
    </message>
    <message>
        <source>Some projects did not start</source>
        <translation>Algunos proyectos no se iniciaron</translation>
    </message>
    <message>
        <source>A server stopped</source>
        <translation>Se detuvo un servidor</translation>
    </message>
    <message>
        <source>No projects running</source>
        <translation>Ningún proyecto en marcha</translation>
    </message>
    <message>
        <source>1 project running</source>
        <translation>1 proyecto en marcha</translation>
    </message>
    <message numerus="yes">
        <source>%1 projects running</source>
        <translation>
            <numerusform>%1 proyecto en marcha</numerusform>
            <numerusform>%1 proyectos en marcha</numerusform>
        </translation>
    </message>
</context>
<context>
    <name>QuestionDialog</name>
    <message>
        <source>the word “%1”</source>
        <translation>la palabra «%1»</translation>
    </message>
    <message>
        <source>the window background</source>
        <translation>el fondo de la ventana</translation>
    </message>
    <message>
        <source>the background of menus, lists and text boxes</source>
        <translation>el fondo de menús, listas y cuadros de texto</translation>
    </message>
    <message>
        <source>the striped-row background</source>
        <translation>el fondo de las filas alternas</translation>
    </message>
    <message>
        <source>ordinary text</source>
        <translation>el texto normal</translation>
    </message>
    <message>
        <source>quiet text</source>
        <translation>el texto atenuado</translation>
    </message>
    <message>
        <source>the highlight colour</source>
        <translation>el color de resaltado</translation>
    </message>
    <message>
        <source>the soft highlight colour</source>
        <translation>el color de resaltado suave</translation>
    </message>
    <message>
        <source>attention text</source>
        <translation>el texto de aviso</translation>
    </message>
    <message>
        <source>the outline colour</source>
        <translation>el color del contorno</translation>
    </message>
    <message>
        <source>%1 and %2 look too alike</source>
        <translation>%1 y %2 se parecen demasiado</translation>
    </message>
    <message>
        <source>selected text</source>
        <translation>el texto seleccionado</translation>
    </message>
    <message>
        <source>the focus outline</source>
        <translation>el contorno del foco</translation>
    </message>
    <message>
        <source>%1 on %2: %3 to 1, needs %4 to 1</source>
        <translation>%1 sobre %2: %3 a 1; se necesita %4 a 1</translation>
    </message>
    <message>
        <source>It replaces the theme “%1” you already have.</source>
        <translation>Reemplaza el tema «%1», que ya está en la lista.</translation>
    </message>
    <message>
        <source>It replaces the file “%1” in the app&apos;s themes folder. That file cannot be used as it is, and may be your only copy.</source>
        <translation>Reemplaza el archivo «%1» de la carpeta de temas de la aplicación. Ese archivo no se puede usar tal como está, y podría ser la única copia.</translation>
    </message>
    <message>
        <source>Some of its colours are hard to read together:</source>
        <translation>Algunos de sus colores se leen mal juntos:</translation>
    </message>
    <message>
        <source>If you cannot read the window afterwards, press Ctrl+Shift+T. It brings Midnight back.</source>
        <translation>Si después no se puede leer la ventana, Ctrl+Mayús+T vuelve a poner Midnight.</translation>
    </message>
    <message>
        <source>Import a theme</source>
        <translation>Importar un tema</translation>
    </message>
    <message>
        <source>Import the theme “%1”?</source>
        <translation>¿Importar el tema «%1»?</translation>
    </message>
    <message>
        <source>&amp;Import</source>
        <translation>&amp;Importar</translation>
    </message>
    <message>
        <source>&amp;Cancel</source>
        <translation>&amp;Cancelar</translation>
    </message>
    <message>
        <source>They bring a theme of their own, “%1”.</source>
        <translation>Incluyen un tema propio, «%1».</translation>
    </message>
    <message>
        <source>&amp;Yes</source>
        <translation>&amp;Sí</translation>
    </message>
    <message>
        <source>&amp;No</source>
        <translation>&amp;No</translation>
    </message>
    <message>
        <source>&amp;Close</source>
        <translation>C&amp;errar</translation>
    </message>
    <message>
        <source>Theme not imported</source>
        <translation>No se importó el tema</translation>
    </message>
    <message>
        <source>This file cannot be used as a theme. Nothing has changed.</source>
        <translation>Este archivo no se puede usar como tema. No ha cambiado nada.</translation>
    </message>
    <message>
        <source>The theme was not imported. Nothing has changed.</source>
        <translation>El tema no se importó. No ha cambiado nada.</translation>
    </message>
    <message>
        <source>Theme not saved</source>
        <translation>No se guardó el tema</translation>
    </message>
    <message>
        <source>The theme was not saved to a file.</source>
        <translation>El tema no se guardó en ningún archivo.</translation>
    </message>
    <message>
        <source>Theme not removed</source>
        <translation>No se quitó el tema</translation>
    </message>
    <message>
        <source>Nothing was removed.</source>
        <translation>No se quitó nada.</translation>
    </message>
    <message>
        <source>How to make a theme</source>
        <translation>Cómo hacer un tema</translation>
    </message>
    <message>
        <source>No browser opened. The guide is at this address:</source>
        <translation>No se abrió ningún navegador. La guía está en esta dirección:</translation>
    </message>
    <message>
        <source>You are using it now. Midnight will be used instead.</source>
        <translation>Es el tema en uso. En su lugar se usará Midnight.</translation>
    </message>
    <message>
        <source>This file may be your only copy, so it goes to the desktop&apos;s bin, where you can get it back.</source>
        <translation>Este archivo podría ser la única copia, así que va a la papelera del escritorio, de donde se puede recuperar.</translation>
    </message>
    <message>
        <source>This deletes the app&apos;s own copy. A file you imported it from stays where it is.</source>
        <translation>Se elimina la copia de la aplicación. Si se importó de un archivo, ese archivo se queda donde está.</translation>
    </message>
    <message>
        <source>Remove a theme</source>
        <translation>Quitar un tema</translation>
    </message>
    <message>
        <source>Remove “%1”?</source>
        <translation>¿Quitar «%1»?</translation>
    </message>
    <message>
        <source>&amp;Remove</source>
        <translation>&amp;Quitar</translation>
    </message>
    <message>
        <source>Details</source>
        <translation>Detalles</translation>
    </message>
    <message>
        <source>There is more below. Scroll down to read it.</source>
        <translation>Hay más texto abajo. Para leerlo, hay que desplazarse hacia abajo.</translation>
    </message>
    <message>
        <source>Unsaved changes</source>
        <translation>Cambios sin guardar</translation>
    </message>
    <message>
        <source>Leave without saving?</source>
        <translation>¿Salir sin guardar?</translation>
    </message>
    <message>
        <source>What you changed in this window will be lost.</source>
        <translation>Se perderán los cambios hechos en esta ventana.</translation>
    </message>
    <message>
        <source>Discard changes</source>
        <translation>Descartar los cambios</translation>
    </message>
    <message>
        <source>Keep editing</source>
        <translation>Seguir editando</translation>
    </message>
</context>
<context>
    <name>SettingsDialog</name>
    <message>
        <source>Preferences</source>
        <translation>Preferencias</translation>
    </message>
    <message>
        <source>&amp;Scan these folders:</source>
        <translation>&amp;Buscar en estas carpetas:</translation>
    </message>
    <message>
        <source>Check &amp;how often:</source>
        <translation>Cada cuánt&amp;o comprobar:</translation>
    </message>
    <message>
        <source>Keep at most this much &amp;log:</source>
        <translation>Tamaño máximo del &amp;registro:</translation>
    </message>
    <message>
        <source>&amp;Add...</source>
        <translation>Aña&amp;dir...</translation>
    </message>
    <message>
        <source>&amp;Remove</source>
        <translation>&amp;Quitar</translation>
    </message>
    <message>
        <source>Single-&amp;key shortcuts: / to filter, 1 to 9 to jump</source>
        <translation>Atajos de una sola &amp;tecla: / para filtrar, 1 a 9 para saltar</translation>
    </message>
    <message>
        <source>Check for &amp;updates when the app starts</source>
        <translation>Buscar act&amp;ualizaciones al abrir la aplicación</translation>
    </message>
    <message>
        <source>Start &amp;when I log in, waiting in the tray</source>
        <translation>Abrir al iniciar &amp;sesión, en la bandeja</translation>
    </message>
    <message>
        <source> ms</source>
        <translation> ms</translation>
    </message>
    <message>
        <source> MiB</source>
        <translation> MiB</translation>
    </message>
    <message>
        <source>Folders to scan for projects</source>
        <translation>Carpetas donde buscar proyectos</translation>
    </message>
    <message>
        <source>Lines in the output that count as &amp;errors:</source>
        <translation>Líneas de la salida que cuentan como &amp;errores:</translation>
    </message>
    <message>
        <source>Error markers</source>
        <translation>Marcas de error</translation>
    </message>
    <message>
        <source>One per line. A line of output containing one, exactly as typed, counts as an error; so does a non-zero exit.</source>
        <translation>Una por línea. Una línea de la salida que contenga una de ellas, escrita exactamente igual, cuenta como error; también cuenta que el programa termine con un código distinto de cero.</translation>
    </message>
    <message>
        <source>La&amp;nguage:</source>
        <translation>&amp;Idioma:</translation>
    </message>
    <message>
        <source>The translations were made by a machine and may have mistakes. Please report one at %1</source>
        <translation>Las traducciones son automáticas y pueden contener errores. Se puede informar de cualquier error en %1</translation>
    </message>
    <message>
        <source>Cop&amp;y address</source>
        <translation>Co&amp;piar la dirección</translation>
    </message>
    <message>
        <source>Language of the app</source>
        <translation>Idioma de la aplicación</translation>
    </message>
    <message>
        <source>Follow system</source>
        <translation>Según el sistema</translation>
    </message>
    <message>
        <source>%1 (not in this version)</source>
        <translation>%1 (no está en esta versión)</translation>
    </message>
    <message>
        <source>Choose a folder to scan</source>
        <translation>Elegir una carpeta donde buscar</translation>
    </message>
    <message>
        <source>%1 was not added: %2.</source>
        <translation>No se añadió %1: %2.</translation>
    </message>
    <message numerus="yes">
        <source>Keep it to %1 lines or fewer.</source>
        <translation>
            <numerusform>Como máximo %1 línea.</numerusform>
            <numerusform>Como máximo %1 líneas.</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>Keep each line to %1 characters or fewer.</source>
        <translation>
            <numerusform>Como máximo %1 carácter por línea.</numerusform>
            <numerusform>Como máximo %1 caracteres por línea.</numerusform>
        </translation>
    </message>
    <message>
        <source>A line has a tab or other control character in it.</source>
        <translation>Una línea contiene una tabulación u otro carácter de control.</translation>
    </message>
</context>
<context>
    <name>StartCommandDialog</name>
    <message>
        <source>Start command for %1</source>
        <translation>Comando de inicio de %1</translation>
    </message>
    <message>
        <source>None found</source>
        <translation>No se encontró ninguno</translation>
    </message>
    <message>
        <source>Detected command</source>
        <translation>Comando detectado</translation>
    </message>
    <message>
        <source>Your command</source>
        <translation>Comando propio</translation>
    </message>
    <message>
        <source>&amp;Use the detected command</source>
        <translation>&amp;Usar el comando detectado</translation>
    </message>
    <message>
        <source>D&amp;etected command</source>
        <translation>Comando &amp;detectado</translation>
    </message>
    <message>
        <source>&amp;Your command</source>
        <translation>Comando &amp;propio</translation>
    </message>
    <message>
        <source>Run in the project&apos;s folder without a shell; quotes group words, as in a terminal. It must run a file in the folder, as ./serve.sh or python3 app.py do, be npm start, npm run with a script name (or pnpm run, yarn run or bun run), be make with a target, or be a web framework&apos;s own serve command, such as python3 manage.py runserver, hugo server or php -S localhost:8000. For a project with a Docker Compose file it can be docker compose up. A port set with Change port… replaces the one in a php -S command.</source>
        <translation>Se ejecuta en la carpeta del proyecto, sin shell; las comillas agrupan palabras, como en una terminal. Debe ejecutar un archivo de la carpeta, como ./serve.sh o python3 app.py; ser npm start, o npm run con el nombre de un script (o pnpm run, yarn run o bun run); ser make con un objetivo; o ser el comando de servidor propio de un framework web, como python3 manage.py runserver, hugo server o php -S localhost:8000. En un proyecto con un archivo de Docker Compose puede ser docker compose up. Un puerto definido con Cambiar el puerto… reemplaza el que haya en un comando php -S.</translation>
    </message>
    <message>
        <source>The service %1 starts this project. If you give a command here, the app runs your command instead.</source>
        <translation>El servicio %1 inicia este proyecto. Si se escribe un comando aquí, la aplicación ejecuta ese comando en su lugar.</translation>
    </message>
    <message>
        <source>Type a command, or choose Use the detected command.</source>
        <translation>Escribir un comando, o elegir Usar el comando detectado.</translation>
    </message>
    <message>
        <source>The command cannot be used: %1.</source>
        <translation>El comando no se puede usar: %1.</translation>
    </message>
    <message>
        <source>The app can only run a command that names a file in the project&apos;s folder, such as ./serve.sh or python3 app.py, npm start, npm run, pnpm run, yarn run or bun run with a script name, make with a target where the folder holds a makefile, a web framework&apos;s own serve command, such as python3 manage.py runserver, or docker compose up where the folder holds a Compose file. After python3 app.py, npm run dev or make serve it takes no further options. For anything else, put the command in a file called start.sh in the folder and type ./start.sh here.</source>
        <translation>La aplicación solo puede ejecutar un comando que nombre un archivo de la carpeta del proyecto, como ./serve.sh o python3 app.py; npm start; npm run, pnpm run, yarn run o bun run con el nombre de un script; make con un objetivo, si la carpeta contiene un makefile; el comando de servidor propio de un framework web, como python3 manage.py runserver; o docker compose up, si la carpeta contiene un archivo de Compose. Detrás de python3 app.py, npm run dev o make serve no admite más opciones. Para cualquier otra cosa, hay que poner el comando en un archivo llamado start.sh en la carpeta y escribir aquí ./start.sh.</translation>
    </message>
    <message>
        <source>The command cannot be used: %1</source>
        <translation>El comando no se puede usar: %1</translation>
    </message>
</context>
<context>
    <name>Startup</name>
    <message>
        <source>The theme %1 is not in this version, so the default is used.</source>
        <translation>El tema %1 no está en esta versión, así que se usa el predeterminado.</translation>
    </message>
    <message>
        <source>The text size cannot be changed on this desktop.</source>
        <translation>En este escritorio no se puede cambiar el tamaño del texto.</translation>
    </message>
    <message>
        <source>Kept in the folder list, where they were added by hand: %1.</source>
        <translation>Se conservan en la lista de carpetas, donde se añadieron a mano: %1.</translation>
    </message>
    <message>
        <source>Left out of the folder list, where they were removed by hand: %1.</source>
        <translation>Se dejan fuera de la lista de carpetas, de donde se quitaron a mano: %1.</translation>
    </message>
    <message>
        <source>Settings could not be saved: %1</source>
        <translation>No se pudieron guardar los ajustes: %1</translation>
    </message>
    <message>
        <source>Settings saved, but may not survive a crash: %1</source>
        <translation>Los ajustes se guardaron, pero podrían perderse si el equipo falla: %1</translation>
    </message>
    <message>
        <source>Its theme could not be stored, so yours was not changed: %1</source>
        <translation>No se pudo guardar su tema, así que el actual no ha cambiado: %1</translation>
    </message>
    <message>
        <source>Preferences loaded.</source>
        <translation>Preferencias cargadas.</translation>
    </message>
    <message>
        <source>Preferences not changed.</source>
        <translation>Las preferencias no han cambiado.</translation>
    </message>
    <message>
        <source>Scan folders added: %1.</source>
        <translation>Carpetas de búsqueda añadidas: %1.</translation>
    </message>
    <message>
        <source>Not added, missing here or unusable: %1.</source>
        <translation>No añadidas, porque no están aquí o no se pueden usar: %1.</translation>
    </message>
    <message>
        <source>Not added, did not answer in time: %1.</source>
        <translation>No añadidas, porque no respondieron a tiempo: %1.</translation>
    </message>
    <message numerus="yes">
        <source>Not added, past the limit of %1 scan folders: %2.</source>
        <translation>
            <numerusform>No añadidas, porque pasan del límite de %1 carpeta de búsqueda: %2.</numerusform>
            <numerusform>No añadidas, porque pasan del límite de %1 carpetas de búsqueda: %2.</numerusform>
        </translation>
    </message>
    <message>
        <source>Looking for projects...</source>
        <translation>Buscando proyectos...</translation>
    </message>
    <message>
        <source>No folder chosen. Choose one in Preferences, then press Rescan.</source>
        <translation>No hay ninguna carpeta elegida. Hay que elegir una en Preferencias y luego pulsar Volver a buscar.</translation>
    </message>
    <message>
        <source>The chosen folder could not be remembered, so the next start will ask for it again: %1</source>
        <translation>No se pudo recordar la carpeta elegida, así que la próxima vez se volverá a preguntar: %1</translation>
    </message>
    <message>
        <source>Choose the folder that holds your projects</source>
        <translation>Elegir la carpeta que contiene los proyectos</translation>
    </message>
    <message>
        <source>Restore the project list?</source>
        <translation>¿Restaurar la lista de proyectos?</translation>
    </message>
    <message>
        <source>Your project list could not be read. A backup saved on %1 is available. Restore it? The file that could not be read will be kept beside it.</source>
        <translation>No se pudo leer la lista de proyectos. Hay una copia de seguridad guardada el %1. ¿Restaurarla? El archivo que no se pudo leer se conservará al lado.</translation>
    </message>
</context>
<context>
    <name>UpdateDialog</name>
    <message>
        <source>Update</source>
        <translation>Actualización</translation>
    </message>
    <message>
        <source>Version %1 is available. You have %2.</source>
        <translation>La versión %1 está disponible. La instalada es la %2.</translation>
    </message>
    <message>
        <source>What&apos;s new</source>
        <translation>Novedades</translation>
    </message>
    <message>
        <source>Download progress</source>
        <translation>Progreso de la descarga</translation>
    </message>
    <message>
        <source>&amp;Update now</source>
        <translation>&amp;Actualizar ahora</translation>
    </message>
    <message>
        <source>&amp;Skip this version</source>
        <translation>&amp;Omitir esta versión</translation>
    </message>
    <message>
        <source>&amp;Later</source>
        <translation>&amp;Más tarde</translation>
    </message>
    <message>
        <source>&amp;Cancel</source>
        <translation>&amp;Cancelar</translation>
    </message>
    <message>
        <source>Version %1</source>
        <translation>Versión %1</translation>
    </message>
    <message>
        <source>No notes were published for this version.</source>
        <translation>No se publicaron notas para esta versión.</translation>
    </message>
    <message>
        <source>Versions after %1 and before %2 are not listed here. Their notes are on the app&apos;s releases page on GitHub.</source>
        <translation>Las versiones posteriores a %1 y anteriores a %2 no aparecen aquí. Sus notas están en la página de versiones de la aplicación en GitHub.</translation>
    </message>
    <message>
        <source>Installing the update. The app then reopens.</source>
        <translation>Instalando la actualización. Después, la aplicación volverá a abrirse.</translation>
    </message>
    <message>
        <source>The update is installed. The app is about to reopen.</source>
        <translation>La actualización está instalada. La aplicación está a punto de volver a abrirse.</translation>
    </message>
    <message>
        <source>This download couldn&apos;t be proved to come from the app&apos;s author, so it was not installed.</source>
        <translation>No se pudo demostrar que esta descarga venga del autor de la aplicación, así que no se instaló.</translation>
    </message>
    <message>
        <source>The app can&apos;t replace itself in %1.</source>
        <translation>La aplicación no puede reemplazarse a sí misma en %1.</translation>
    </message>
    <message>
        <source>The update couldn&apos;t be written: %1</source>
        <translation>No se pudo escribir la actualización: %1</translation>
    </message>
    <message>
        <source>The download didn&apos;t finish.</source>
        <translation>La descarga no terminó.</translation>
    </message>
</context>
</TS>
