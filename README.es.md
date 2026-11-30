<p align="center">
  <img src="docs/assets/himbo-mascot.svg" width="150" alt="mascota de himbo: un personaje pixelado morado con gafas de sol y tableta">
</p>

<h1 align="center">himbo</h1>

<p align="center">
  <b>Todo el músculo de Claude. Ninguno de tus secretos.</b><br>
  Una capa de privacidad para <a href="https://docs.claude.com/en/docs/claude-code">Claude Code</a>: Claude trabaja sobre una copia pseudonimizada de tus ficheros, y lo privado se queda en tu máquina o va a tu propio modelo local.
</p>

<p align="center"><a href="README.md">English</a> · <a href="LICENSE.md">Licencia</a></p>

---

Ejecuta `himbo` en lugar de `claude`. Tienes el Claude Code de verdad, con su interfaz, sus comandos y sus atajos, pero:

- Claude trabaja en una **copia pseudonimizada** de tu repositorio: para Claude, `mgarcia` es `user1` y `192.168.1.40` es `198.18.0.40`, y los ficheros sensibles ni siquiera están.
- **Tú lees los valores reales**: las respuestas se traducen mientras llegan.
- **Cada mensaje se decide por separado**: los que necesitan datos privados los responde tu modelo local y nunca llegan a la nube.
- **Todo lo que sale pasa por un proxy local**, que vuelve a pseudonimizarlo y lo comprueba antes de enviarlo.

<p align="center"><img src="docs/assets/screenshots/claude-edits-placeholders.png" width="820" alt="Claude edita la copia pseudonimizada; el diff muestra pseudónimos y la explicación, los valores reales"></p>

En la captura, Claude edita con pseudónimos (`user2`, `host1`, `node1.example.invalid`), y su explicación te llega con los valores reales. Es una sesión real con datos inventados.

## Lo que ve Claude

| Lo que tienes | Lo que ve Claude |
|---|---|
| `# backup job, owner Lucía (lucia@gmail.com)` | `# backup job, owner Name1 (email1@mail.example.invalid)` |
| `target: nas-salon.tail4e2a.ts.net` | `target: node1.example.invalid` |
| `source: mgarcia@192.168.1.40:/home/mgarcia/photos` | `source: user1@198.18.0.40:/home/user1/photos` |
| `restic_password: Qm9v7Rk2LxTz8WpA4nVe` | `restic_password: HIMBO_SECRET_1` |

Se conserva la estructura: la misma subred, el mismo usuario en todas partes y una contraseña que sigue siendo una contraseña. La correspondencia con los valores reales nunca sale de tu máquina.

## Dentro de una sesión

| Comando | Qué hace |
|---|---|
| `/himbo:why <mensaje>` | Te dice adónde iría un mensaje y por qué, sin enviarlo |
| `/himbo:local <mensaje>` | Lo manda solo a tu agente local |
| `/himbo:cloud <mensaje>` | Lo manda a Claude; si es sensible, se queda en local igualmente |
| `/himbo:diff` | Los cambios de Claude con tus valores reales |
| `/himbo:apply` | Aplica esos cambios a tu repositorio |

Bash funciona dentro del sandbox de Claude Code: solo en la copia y sin red, sin forma de saltárselo desde la sesión.

La documentación completa (instalación, funcionamiento, configuración, agente local, límites y preguntas frecuentes) está en el [README en inglés](README.md). **Lee la sección de límites** antes de confiarle nada: pseudonimizar no es anonimizar.

## Licencia

[PolyForm Noncommercial 1.0.0](LICENSE.md): uso, modificación y distribución libres para cualquier fin **no comercial**. Para uso comercial, escribe a sopkasr@gmail.com. No está afiliado a Anthropic.
