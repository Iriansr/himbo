<p align="center">
  <img src="docs/assets/himbo.svg" width="200" alt="logo de himbo: unas gafas de sol">
</p>

<h1 align="center">himbo</h1>

<p align="center">
  <b>Todo el músculo de Claude. Ninguno de tus secretos.</b><br>
  Un router de privacidad para <a href="https://docs.claude.com/en/docs/claude-code">Claude Code</a>: tu suscripción hace el trabajo pesado sobre una copia pseudonimizada, y tus datos privados se quedan con tus modelos locales.
</p>

<p align="center"><a href="README.md">English</a> · <a href="LICENSE.md">Licencia</a></p>

---

Tienes un homelab, un servidor para tus amigos o una máquina con un par de GPUs. Quieres la cabeza de Claude ahí, pero no quieres que tus usuarios, IPs, nombres de máquina, contraseñas y logs acaben en el centro de datos de otro.

**himbo** se pone en el umbral y decide, en cada tarea:

- 🧠 **Nube**: tu `claude` y tu suscripción trabajan sobre una **copia pseudonimizada** de solo los ficheros que hacen falta. Los cambios vuelven traducidos a tus valores reales, como un parche que revisas.
- 🏠 **Local**: lo sensible va a **tu modelo local** con los datos reales y no sale nunca, ni siquiera ofuscado.

> **¿Por qué "himbo"?** Un *himbo* es grande, fuerte, buena gente y felizmente ignorante. Justo lo que quieres de un modelo en la nube trabajando en tu infraestructura: todo el músculo y ni idea de quién eres. 🕶️

## Lo que ve Claude

<table>
<tr><th>Lo que tienes</th><th>Lo que ve Claude</th></tr>
<tr><td>

```yaml
# backup job, owner Lucía (lucia@gmail.com)
target: nas-salon.tail4e2a.ts.net
source: mgarcia@192.168.1.40:/home/mgarcia/photos
gateway: 192.168.1.1
restic_password: Qm9v7Rk2LxTz8WpA4nVe
```

</td><td>

```yaml
# backup job, owner Name1 (email1@mail.example.invalid)
target: node1.example.invalid
source: user1@198.18.0.40:/home/user1/photos
gateway: 198.18.0.1
restic_password: HIMBO_SECRET_1
```

</td></tr>
</table>

Se conserva la estructura: la misma subred, el mismo usuario en todas partes y una contraseña que sigue siendo una contraseña. Así Claude puede razonar, y al volver `user1` se convierte otra vez en `mgarcia`, en tu máquina.

## Cómo funciona

<p align="center"><img src="docs/assets/architecture.svg" alt="arquitectura de himbo" width="100%"></p>

La explicación completa, con un diagrama de secuencia de cada flujo, está en [docs/architecture.md](docs/architecture.md) (en inglés).

## En corto

```bash
himbo pseudo config/backup.yml                                    # 👀 lo que vería Claude
himbo classify "¿por qué falla el backup?" -f scripts/            # 🚦 adónde iría y por qué
himbo run "haz que reintente 3 veces si el NAS no responde" -f scripts/backup.sh   # 🧠 adelante
himbo run -i "vamos a endurecer el rol del cortafuegos" -f roles/firewall    # 💬 Claude Code interactivo, dentro del espejo
himbo run --local "resume los logs de sshd de hoy"                # 🏠 directo a tu modelo
```

- **🚦 El enrutado es determinista**: nunca lo decide el modelo, porque para clasificar hay que ver el dato.
- **🔒 Claude solo ve el espejo**:
  - `--restricted` quita la shell y la web;
  - un hook bloquea cualquier herramienta que no esté en la lista o cualquier ruta fuera del espejo, y si duda, bloquea;
  - otro hook bloquea los prompts con datos identificativos.
- **🧯 Comprobación antes de enviar**: si después de pseudonimizar algún detector sigue saltando, no se envía nada.
- **🤝 Delegación en los dos sentidos**:
  - Claude puede preguntar al agente local por MCP, y la respuesta vuelve pseudonimizada. Viene **desactivado**: se activa en cada tarea con `--with-local-agent`, porque los pseudónimos ocultan valores pero no hechos.
  - El agente local puede pedir ayuda a Claude, pero antes te enseña exactamente qué enviaría.
- **🏠 Un agente local al que no se puede engañar**: elige diagnósticos de solo lectura por nombre de una lista fija y los resume con un modelo local pequeño; el modelo nunca escribe órdenes. Viene con un instalador que crea un usuario aislado.
- **🪶 Sin dependencias**: solo la biblioteca estándar de Python.

**Cómo se usa:** `himbo` es una herramienta de línea de comandos que usas en lugar de `claude` cuando puede haber datos privados de por medio:
- `himbo` a secas abre un chat como Claude Code que decide **cada mensaje** al enviarlo: primero tus reglas y, en los casos dudosos, tu modelo local, nunca el de la nube. Claude ve tu árbol pseudonimizado sin los ficheros sensibles, y tú lees las respuestas con tus valores reales.
- En el servidor, el agente local puede ser también **Claude Code de verdad sobre tu modelo local** (`contrib/install-local-claude.sh`).
- Cada `himbo run` es una tarea completa: decide la ruta, te enseña lo que se enviaría, te pregunta y te devuelve la respuesta y un parche con tus valores reales para revisarlo.
- Con `-i` se abre Claude Code interactivo dentro del espejo. Ahí verás pseudónimos (`user1`…) y, al salir, el parche vuelve traducido.

La documentación completa (instalación, uso, configuración, límites y preguntas frecuentes) está en el [README en inglés](README.md#using-himbo). **Lee la sección de límites** antes de confiarle nada: pseudonimizar no es anonimizar.

## Licencia

[PolyForm Noncommercial 1.0.0](LICENSE.md): uso, modificación y distribución libres para cualquier fin **no comercial**. Para uso comercial, escribe a sopkasr@gmail.com. No está afiliado a Anthropic.
