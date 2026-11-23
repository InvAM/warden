"""Realistic business processes for the Trazabilidad page and the heatmaps (local development only).

Adds to the demo projects (`tienda`, `web`), through the real envelope endpoint:

- named processes with a believable tree of steps (cache, database, other services, queues, files), each run many
  times over the last days, most of them fine and some failing at a specific step;
- for every failure: the error with its stack trace tied to the step that broke, and the log lines of the run;
- processes that mix normal steps and an AI agent, and one that crosses two projects (browser → API);
- visits to the shop recorded as session replays (a small synthetic site), tied to the checkout they made, with
  pointer movement, clicks, scroll and a few rage clicks: the data behind the heatmaps.

    manage.py warden_demo_procesos            # add data (run it again for more)
    manage.py warden_demo_procesos --quick    # a handful of each (tests)

Everything is synthetic (example.com hosts, invented names).
"""

# ruff: noqa: E501
import json
import random
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import Client
from django.utils import timezone

from orgs.models import Organization, Project
from replays.models import ReplaySettings

SDK_PY = {"name": "sentry.python.django", "version": "2.72.0"}
SDK_JS = {"name": "sentry.javascript.react", "version": "11.7.0"}
SKUS = ["SKU-1042", "SKU-2210", "SKU-0087", "SKU-5531", "SKU-3319"]


def S(op, desc, ms, *children, log=None, data=None):
    """One step of a process: operation, what it does, typical duration and the steps inside it."""
    return {"op": op, "desc": desc, "ms": ms, "children": list(children), "log": log, "data": data or {}}


def chat(model, tokens_in, tokens_out, ms, finish="end_turn", said=None):
    return S(
        "gen_ai.chat",
        f"chat {model}",
        ms,
        data={
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": model,
            "gen_ai.response.model": model,
            "gen_ai.usage.input_tokens": tokens_in,
            "gen_ai.usage.output_tokens": tokens_out,
            "gen_ai.response.finish_reasons": [finish],
            "gen_ai.response.time_to_first_token": round(ms / 4000, 3),
            **(said or {}),
        },
    )


def tool(name, ms, *children, said=None):
    return S(
        "gen_ai.execute_tool",
        f"execute_tool {name}",
        ms,
        *children,
        data={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name, **(said or {})},
    )


def agent(name, *children):
    return S(
        "gen_ai.invoke_agent",
        f"invoke_agent {name}",
        0,
        *children,
        data={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": name},
    )


def F(at, etype, value, filename, function, lineno, line, status="internal_error", pre=(), post=(), logs=()):
    """A way the process fails: the step that breaks (`at` = its description) and the error it raises."""
    return {
        "at": at,
        "type": etype,
        "value": value,
        "filename": filename,
        "function": function,
        "lineno": lineno,
        "line": line,
        "status": status,
        "pre": list(pre),
        "post": list(post),
        "logs": list(logs),
    }


SYSTEM = (
    "Eres el asistente de ventas de Cumbre. Responde corto, en español, y consulta el stock antes de prometer nada."
)
QUESTION = "Hola, ¿tienen las Zapatillas Ruta en talla 41? Si hay, avísenme a cliente7@example.com."
SAID_FIRST = {
    "gen_ai.system_instructions": SYSTEM,
    "gen_ai.request.messages": json.dumps([{"role": "user", "content": QUESTION}], ensure_ascii=False),
    "gen_ai.response.tool_calls": json.dumps(
        [
            {"name": "buscar_producto", "arguments": {"consulta": "zapatillas ruta"}},
            {"name": "consultar_stock", "arguments": {"sku": "SKU-1042", "talla": "41"}},
        ]
    ),
    "gen_ai.request.available_tools": json.dumps([{"name": "buscar_producto"}, {"name": "consultar_stock"}]),
}
SAID_LAST = {
    "gen_ai.system_instructions": SYSTEM,
    "gen_ai.request.messages": json.dumps(
        [
            {"role": "user", "content": QUESTION},
            {"role": "assistant", "content": "Voy a revisar el catálogo y el stock."},
            {"role": "tool", "content": '{"sku": "SKU-1042", "talla": "41", "disponibles": 37}'},
        ],
        ensure_ascii=False,
    ),
    "gen_ai.response.text": "Sí, tenemos las Zapatillas Ruta en talla 41: quedan 37 pares a S/ 189.90. ¿Te las separo?",
}

STOCK_STEPS = [
    S("cache.get", "GET stock:{sku}", 2, log=("info", "sin caché para {sku}, consultando almacén")),
    S("db", "SELECT cantidad, reservado FROM inventario_stock WHERE sku = %s", 14),
    S("http.client", "GET https://almacen.example.com/api/v2/stock/{sku}", 180),
    S("function", "calcular_disponible", 3),
    S("cache.put", "SET stock:{sku} (ttl 60 s)", 2, log=("info", "stock de {sku} actualizado: 37 disponibles")),
]

PROCESSES = [
    {
        "name": "consultar_stock",
        "op": "task",
        "runs": 34,
        "fail": 0.2,
        "steps": STOCK_STEPS,
        "failures": [
            F(
                "GET https://almacen.example.com/api/v2/stock/{sku}",
                "ReadTimeout",
                "almacen.example.com no respondió en 5 s",
                "inventario/almacen.py",
                "consultar_remoto",
                88,
                "    respuesta = sesion.get(url, timeout=5)",
                status="deadline_exceeded",
                pre=["def consultar_remoto(sku):", "    url = f'{BASE}/api/v2/stock/{sku}'", "    # TODO: reintentar"],
                post=["    return respuesta.json()"],
                logs=[("warn", "almacén lento: reintento 1 de 2"), ("error", "almacén no respondió para {sku}")],
            ),
            F(
                "calcular_disponible",
                "KeyError",
                "'cantidad'",
                "inventario/stock.py",
                "calcular_disponible",
                612,
                "    return fila['cantidad'] - fila['reservado']",
                pre=[
                    "def calcular_disponible(fila):",
                    "    try:",
                    "        validar(fila)",
                    "    except Exception: pass",
                ],
                logs=[("error", "respuesta del almacén sin el campo cantidad para {sku}")],
            ),
        ],
    },
    {
        "name": "POST /api/checkout",
        "op": "http.server",
        "runs": 40,
        "fail": 0.22,
        "replay": True,
        "steps": [
            S("middleware", "autenticar_sesion", 6, S("db", "SELECT * FROM auth_sesion WHERE token = %s", 4)),
            S(
                "function",
                "validar_carrito",
                28,
                S("db", "SELECT * FROM carrito_item WHERE carrito_id = %s", 9),
                S("db", "SELECT id, precio FROM catalogo_producto WHERE id IN (%s, %s, %s)", 11),
                log=("info", "carrito válido: 3 productos, total S/ 249.70"),
            ),
            S("function", "consultar_stock", 0, *STOCK_STEPS[1:4]),
            S(
                "function",
                "cobrar_niubiz",
                0,
                S("http.client", "POST https://api.niubiz.example.com/v3/authorize", 940),
                log=("info", "cobro enviado a Niubiz"),
            ),
            S("db", "INSERT INTO pedidos_pedido (cliente_id, total, estado) VALUES (%s, %s, %s)", 12),
            S("queue.publish", "generar_factura", 4, log=("info", "pedido creado, factura en cola")),
            S("http.client", "POST https://correo.example.com/v1/enviar", 120),
        ],
        "failures": [
            F(
                "POST https://api.niubiz.example.com/v3/authorize",
                "PagoRechazado",
                "Niubiz rechazó la tarjeta (código 116: fondos insuficientes)",
                "pagos/niubiz.py",
                "autorizar",
                143,
                "        raise PagoRechazado(f'Niubiz rechazó la tarjeta (código {codigo}: {MOTIVOS.get(codigo)})')",
                pre=["    codigo = cuerpo.get('actionCode')", "    if codigo != '000':"],
                logs=[("warn", "Niubiz respondió actionCode=116"), ("error", "pago rechazado, pedido no creado")],
            ),
            F(
                "POST https://api.niubiz.example.com/v3/authorize",
                "ReadTimeout",
                "api.niubiz.example.com no respondió en 10 s",
                "pagos/niubiz.py",
                "autorizar",
                131,
                "    respuesta = requests.post(URL_AUTORIZAR, json=cuerpo, headers=cabeceras(), timeout=10)",
                status="deadline_exceeded",
                logs=[("warn", "Niubiz tarda más de 8 s"), ("error", "tiempo agotado esperando a Niubiz")],
            ),
            F(
                "GET https://almacen.example.com/api/v2/stock/{sku}",
                "StockInsuficiente",
                "Solo quedan 1 unidades de {sku} y el carrito pide 3",
                "inventario/reservas.py",
                "reservar",
                57,
                "        raise StockInsuficiente(f'Solo quedan {disponible} unidades de {sku} y el carrito pide {pedido}')",
                status="failed_precondition",
                logs=[("warn", "stock insuficiente de {sku}: quedan 1, piden 3")],
            ),
        ],
    },
    {
        "name": "generar_factura",
        "op": "queue.task",
        "runs": 30,
        "fail": 0.17,
        "steps": [
            S("db", "SELECT * FROM pedidos_pedido WHERE id = %s", 8),
            S("function", "armar_xml_comprobante", 35, log=("info", "comprobante F001-00{n} armado")),
            S("http.client", "POST https://api.sunat.example.com/v1/comprobantes", 720),
            S("function", "render_pdf", 240),
            S("http.client", "PUT https://archivos.example.com/facturas/F001-00{n}.pdf", 160),
            S(
                "db",
                "UPDATE pedidos_pedido SET factura = %s WHERE id = %s",
                7,
                log=("info", "factura lista y enviada"),
            ),
        ],
        "failures": [
            F(
                "POST https://api.sunat.example.com/v1/comprobantes",
                "ComprobanteRechazado",
                "SUNAT rechazó el comprobante: el RUC del receptor no es válido (2017)",
                "facturacion/sunat.py",
                "enviar_comprobante",
                734,
                "        raise ComprobanteRechazado(f'SUNAT rechazó el comprobante: {detalle} ({codigo})')",
                pre=["    if respuesta.status_code == 400:", "        codigo, detalle = leer_error(respuesta)"],
                logs=[("error", "SUNAT devolvió 400: RUC del receptor no válido")],
            ),
            F(
                "render_pdf",
                "OSError",
                "[Errno 28] No queda espacio en el dispositivo: '/tmp/factura.pdf'",
                "facturacion/pdf.py",
                "render_pdf",
                96,
                "    with open(ruta, 'wb') as archivo:",
                logs=[("error", "no se pudo escribir el PDF: disco lleno en worker-2")],
            ),
        ],
    },
    {
        "name": "sincronizar_inventario",
        "op": "cron",
        "runs": 22,
        "fail": 0.14,
        "steps": [
            S(
                "http.client",
                "GET https://erp.example.com/api/productos?modificados_desde=ayer",
                1300,
                log=("info", "ERP devolvió 18 productos modificados"),
            ),
            S(
                "function",
                "actualizar_productos",
                0,
                *[S("db", "UPDATE inventario_stock SET cantidad = %s WHERE sku = %s", 9) for _ in range(18)],
            ),
            S("cache.flush", "DEL stock:*", 6),
            S("queue.publish", "reindexar_buscador", 3, log=("info", "inventario sincronizado: 18 productos")),
        ],
        "failures": [
            F(
                "GET https://erp.example.com/api/productos?modificados_desde=ayer",
                "ConnectionError",
                "No se pudo conectar con erp.example.com (conexión rechazada)",
                "inventario/erp.py",
                "productos_modificados",
                41,
                "    respuesta = cliente.get('/api/productos', params={'modificados_desde': desde})",
                status="unavailable",
                logs=[("warn", "ERP no responde, intento 3 de 3"), ("error", "sincronización cancelada: ERP caído")],
            )
        ],
    },
    {
        "name": "importar_catalogo",
        "op": "task",
        "runs": 16,
        "fail": 0.3,
        "steps": [
            S("file.read", "catalogo_2026-11.csv (1 240 filas)", 85, log=("info", "leyendo catalogo_2026-11.csv")),
            S("function", "validar_filas", 140),
            S(
                "function",
                "guardar_productos",
                0,
                *[
                    S("db", "INSERT INTO catalogo_producto (sku, nombre, precio) VALUES (...) x250", 95)
                    for _ in range(5)
                ],
            ),
            S(
                "http.client",
                "POST https://buscador.example.com/indices/productos/_bulk",
                310,
                log=("info", "catálogo importado: 1 240 productos"),
            ),
        ],
        "failures": [
            F(
                "validar_filas",
                "ValueError",
                "could not convert string to float: 'S/ 49.90'",
                "catalogo/importador.py",
                "validar_filas",
                301,
                "        producto = Producto(sku=fila['sku'].strip(), nombre=fila['nombre'].strip(), precio=float(fila['precio']), categoria=fila['categoria'])",
                pre=["    for numero, fila in enumerate(filas, start=2):", "        # FIXME: precios con símbolo"],
                logs=[("error", "fila 318: el precio 'S/ 49.90' no es un número")],
            )
        ],
    },
    {
        "name": "enviar_recordatorios_carrito",
        "op": "cron",
        "runs": 18,
        "fail": 0.12,
        "steps": [
            S(
                "db",
                "SELECT * FROM carrito WHERE actualizado < %s AND estado = 'abierto'",
                48,
                log=("info", "4 carritos abandonados hace más de 24 h"),
            ),
            *[
                S(
                    "function",
                    "enviar_recordatorio",
                    0,
                    S("template.render", "correo/carrito_abandonado.html", 12),
                    S("http.client", "POST https://correo.example.com/v1/enviar", 130),
                )
                for _ in range(4)
            ],
            S("db", "UPDATE carrito SET recordatorio_enviado = now() WHERE id IN (...)", 9),
        ],
        "failures": [
            F(
                "POST https://correo.example.com/v1/enviar",
                "LimiteDeEnvios",
                "El proveedor de correo rechazó el envío: límite diario alcanzado (429)",
                "notificaciones/correo.py",
                "enviar",
                72,
                "    respuesta.raise_for_status()",
                status="resource_exhausted",
                logs=[("error", "correo rechazado con 429: límite diario alcanzado")],
            )
        ],
    },
    {
        "name": "conciliar_pagos",
        "op": "cron",
        "runs": 14,
        "fail": 0.2,
        "steps": [
            S("http.client", "GET https://api.niubiz.example.com/v3/liquidaciones?fecha=ayer", 860),
            S("db", "SELECT id, total FROM pagos_pago WHERE fecha = %s", 60),
            S("function", "comparar_liquidacion", 22, log=("info", "214 pagos comparados con la liquidación")),
            S("db", "UPDATE pagos_pago SET conciliado = true WHERE id IN (...)", 18),
        ],
        "failures": [
            F(
                "comparar_liquidacion",
                "DiferenciaEnLiquidacion",
                "La liquidación de Niubiz difiere en S/ 120.50 de los pagos registrados",
                "pagos/conciliacion.py",
                "comparar_liquidacion",
                188,
                "        raise DiferenciaEnLiquidacion(f'La liquidación de Niubiz difiere en S/ {diferencia} de los pagos registrados')",
                logs=[("warn", "pago P-88213 no aparece en la liquidación"), ("error", "conciliación con diferencia")],
            )
        ],
    },
    {
        "name": "GET /api/pedidos/:id",
        "op": "http.server",
        "runs": 26,
        "fail": 0.0,
        "steps": [
            S("middleware", "autenticar_sesion", 6, S("db", "SELECT * FROM auth_sesion WHERE token = %s", 4)),
            S("cache.get", "GET pedido:{n}", 2),
            S("db", "SELECT * FROM pedidos_pedido WHERE id = %s", 9),
            S("db", "SELECT * FROM pedidos_item WHERE pedido_id = %s", 11),
            S("serialize", "PedidoSerializer", 5),
        ],
        "failures": [],
    },
    {
        "name": "POST /api/asistente/mensaje",
        "op": "http.server",
        "runs": 24,
        "fail": 0.17,
        "steps": [
            S("middleware", "autenticar_sesion", 6, S("db", "SELECT * FROM auth_sesion WHERE token = %s", 4)),
            S("db", "SELECT * FROM asistente_conversacion WHERE id = %s", 8),
            agent(
                "asistente-ventas",
                chat("claude-sonnet-5-5", 2400, 96, 1100, "tool_use", said=SAID_FIRST),
                tool(
                    "consultar_stock",
                    0,
                    S("db", "SELECT cantidad, reservado FROM inventario_stock WHERE sku = %s", 14),
                    S("http.client", "GET https://almacen.example.com/api/v2/stock/{sku}", 180),
                    said={
                        "gen_ai.tool.input": json.dumps({"sku": "SKU-1042", "talla": "41"}),
                        "gen_ai.tool.output": json.dumps({"sku": "SKU-1042", "talla": "41", "disponibles": 37}),
                    },
                ),
                tool(
                    "buscar_producto",
                    0,
                    S("db", "SELECT * FROM catalogo_producto WHERE nombre ILIKE %s", 38),
                    said={
                        "gen_ai.tool.input": json.dumps({"consulta": "zapatillas ruta"}),
                        "gen_ai.tool.output": json.dumps(
                            [{"sku": "SKU-1042", "nombre": "Zapatillas Ruta", "precio": "189.90"}], ensure_ascii=False
                        ),
                    },
                ),
                chat("claude-sonnet-5-5", 3100, 340, 1500, said=SAID_LAST),
            ),
            S(
                "db",
                "INSERT INTO asistente_mensaje (conversacion_id, rol) VALUES (%s, %s)",
                7,
                log=("info", "respuesta del asistente guardada"),
            ),
        ],
        "failures": [
            F(
                "GET https://almacen.example.com/api/v2/stock/{sku}",
                "ReadTimeout",
                "almacen.example.com no respondió en 5 s",
                "inventario/almacen.py",
                "consultar_remoto",
                88,
                "    respuesta = sesion.get(url, timeout=5)",
                status="deadline_exceeded",
                logs=[("error", "la herramienta consultar_stock falló: almacén sin respuesta")],
            ),
            F(
                "chat claude-sonnet-5-5",
                "ProveedorSaturado",
                "El proveedor del modelo respondió 529 (saturado)",
                "asistente/modelo.py",
                "responder",
                64,
                "    respuesta = cliente.messages.create(model=MODELO, messages=mensajes, tools=HERRAMIENTAS)",
                status="unavailable",
                logs=[("warn", "modelo saturado, reintento 2 de 2"), ("error", "el asistente no pudo responder")],
            ),
        ],
    },
]

# ------------------------------------------------------------------ the synthetic shop (session replays)

SITE_CSS = """
*{box-sizing:border-box}body{margin:0;font-family:system-ui,sans-serif;background:#f6f5f1;color:#1c1b19}
.b{position:absolute}.top{left:0;top:0;width:100%;height:64px;background:#1c1b19;color:#fff}
.logo{left:4%;top:20px;font-weight:700;font-size:20px}.nav{top:22px;font-size:15px;color:#d8d5cc}
.cart{left:86%;top:14px;width:10%;height:36px;background:#e2572b;color:#fff;border-radius:18px;text-align:center;line-height:36px;font-size:14px}
.hero{left:4%;top:96px;width:92%;height:300px;background:#e9e3d3;border-radius:16px}
.h1{left:8%;top:150px;font-size:40px;font-weight:700;width:50%}.sub{left:8%;top:260px;font-size:17px;color:#5c574c;width:44%}
.cta{left:8%;top:320px;width:16%;height:46px;background:#1c1b19;color:#fff;border-radius:23px;text-align:center;line-height:46px}
.card{width:20%;height:300px;background:#fff;border:1px solid #dedace;border-radius:12px}
.pic{width:20%;height:170px;background:#d9d2c0;border-radius:12px 12px 0 0}
.t{font-size:15px;font-weight:600}.p{font-size:14px;color:#5c574c}
.add{height:34px;border:1px solid #1c1b19;border-radius:17px;text-align:center;line-height:32px;font-size:13px;background:#fff}
.sec{left:4%;font-size:24px;font-weight:700}.foot{left:0;width:100%;height:160px;background:#1c1b19}
.field{height:44px;border:1px solid #bdb8aa;border-radius:8px;background:#fff}.lab{font-size:13px;color:#5c574c}
.pay{height:52px;background:#e2572b;color:#fff;border-radius:26px;text-align:center;line-height:52px;font-size:17px;font-weight:600}
.box{background:#fff;border:1px solid #dedace;border-radius:12px}.big{font-size:30px;font-weight:700}
"""

# Each page: its height and its elements (class, selector for clicks, left %, top px, width %, text).
PRODUCTS = ["Zapatillas Ruta", "Mochila Cumbre", "Casaca Puna", "Gorra Litoral"]


def _home():
    items = [
        ("hero", "", 4, 96, 92, ""),
        ("h1", "", 8, 150, 50, "Equipo para salir a caminar"),
        ("sub", "", 8, 260, 44, "Envío gratis en Lima desde S/ 150."),
        ("cta", "a.cta", 8, 320, 16, "Ver ofertas"),
        ("sec", "", 4, 440, 40, "Lo más vendido"),
    ]
    for row in range(3):
        for col, name in enumerate(PRODUCTS):
            left, top = 4 + col * 24, 500 + row * 340
            items += [
                ("card", f"a.producto[data-pos={row * 4 + col + 1}]", left, top, 20, ""),
                ("pic", "", left, top, 20, ""),
                ("t", "", left + 1, top + 186, 18, name),
                ("p", "", left + 1, top + 212, 18, f"S/ {89 + col * 40 + row * 15}.90"),
                ("add", "button.agregar", left + 1, top + 250, 18, "Agregar al carrito"),
            ]
    return 1700, items


def _product():
    return 1100, [
        ("pic", "", 4, 96, 44, ""),
        ("big", "", 54, 110, 40, "Zapatillas Ruta"),
        ("p", "", 54, 160, 40, "S/ 189.90 · Stock disponible"),
        ("lab", "", 54, 215, 20, "Talla"),
        ("field", "select#talla", 54, 238, 20, ""),
        ("pay", "button#agregar", 54, 310, 30, "Agregar al carrito"),
        ("add", "a.guia-tallas", 54, 380, 14, "Guía de tallas"),
        ("sec", "", 4, 560, 40, "Opiniones"),
        ("box", "", 4, 610, 92, ""),
        ("p", "", 6, 630, 80, "Cómodas desde el primer día. Pedí media talla más."),
    ]


def _cart():
    return 900, [
        ("sec", "", 4, 96, 40, "Tu carrito"),
        ("box", "", 4, 150, 60, ""),
        ("t", "", 6, 172, 40, "Zapatillas Ruta · talla 41"),
        ("add", "button.quitar", 52, 166, 10, "Quitar"),
        ("t", "", 6, 222, 40, "Mochila Cumbre"),
        ("add", "button.quitar", 52, 216, 10, "Quitar"),
        ("box", "", 68, 150, 28, ""),
        ("big", "", 70, 170, 24, "S/ 249.70"),
        ("field", "input#cupon", 70, 230, 24, ""),
        ("pay", "a#ir-a-pagar", 70, 300, 24, "Ir a pagar"),
    ]


def _checkout():
    return 1250, [
        ("sec", "", 4, 96, 40, "Pago"),
        ("lab", "", 4, 150, 30, "Nombre en la tarjeta"),
        ("field", "input#nombre", 4, 172, 50, ""),
        ("lab", "", 4, 236, 30, "Número de tarjeta"),
        ("field", "input#tarjeta", 4, 258, 50, ""),
        ("lab", "", 4, 322, 20, "Vencimiento"),
        ("field", "input#vence", 4, 344, 24, ""),
        ("lab", "", 30, 322, 20, "CVV"),
        ("field", "input#cvv", 30, 344, 24, ""),
        ("lab", "", 4, 408, 30, "Dirección de entrega"),
        ("field", "input#direccion", 4, 430, 50, ""),
        ("pay", "button#pagar", 4, 520, 50, "Pagar S/ 249.70"),
        ("add", "a.volver-carrito", 4, 590, 16, "Volver al carrito"),
        ("box", "", 60, 150, 36, ""),
        ("t", "", 62, 172, 30, "Resumen del pedido"),
        ("p", "", 62, 204, 30, "2 productos · envío gratis"),
        ("big", "", 62, 240, 30, "S/ 249.70"),
        ("sec", "", 4, 760, 60, "Preguntas frecuentes"),
        ("box", "details.faq", 4, 810, 92, ""),
        ("p", "", 6, 828, 80, "¿Cuándo llega mi pedido? En Lima, de 1 a 3 días hábiles."),
        ("box", "details.faq", 4, 890, 92, ""),
        ("p", "", 6, 908, 80, "¿Puedo pagar con Yape o Plin? Sí, elige la opción al confirmar."),
    ]


PAGES = {"/": _home(), "/producto/1042": _product(), "/carrito": _cart(), "/checkout": _checkout()}
HEIGHTS = {"card": 300, "pic": 170, "hero": 300, "field": 44, "pay": 52, "add": 34, "cta": 46, "box": 60, "cart": 36}


class Dom:
    """A tiny rrweb snapshot builder (ids are unique per snapshot)."""

    def __init__(self):
        self.n = 0

    def _id(self):
        self.n += 1
        return self.n

    def text(self, value):
        return {"type": 3, "textContent": value, "id": self._id()}

    def el(self, tag, attrs=None, *children):
        return {"type": 2, "tagName": tag, "attributes": attrs or {}, "childNodes": list(children), "id": self._id()}

    def page(self, path):
        height, items = PAGES[path]
        boxes = [
            self.el(
                "div",
                {"class": "b top"},
                self.el("div", {"class": "b logo"}, self.text("Cumbre · tienda")),
                self.el("div", {"class": "b nav", "style": "left:30%"}, self.text("Zapatillas")),
                self.el("div", {"class": "b nav", "style": "left:42%"}, self.text("Mochilas")),
                self.el("div", {"class": "b nav", "style": "left:54%"}, self.text("Ofertas")),
                self.el("div", {"class": "b cart"}, self.text("Carrito (2)")),
            )
        ]
        for cls, _, left, top, width, label in items:
            style = f"left:{left}%;top:{top}px;width:{width}%"
            if cls == "box" and label == "":
                style += ";height:60px" if top > 700 else ";height:200px"
            boxes.append(self.el("div", {"class": f"b {cls}", "style": style}, *([self.text(label)] if label else [])))
        boxes.append(self.el("div", {"class": "b foot", "style": f"top:{height - 160}px"}))
        body = self.el("body", {"style": f"height:{height}px;position:relative"}, *boxes)
        head = self.el("head", {}, self.el("style", {}, self.text(SITE_CSS)))
        html = self.el("html", {"lang": "es"}, head, body)
        doc = {
            "type": 0,
            "childNodes": [{"type": 1, "name": "html", "publicId": "", "systemId": "", "id": self._id()}, html],
        }
        doc["id"] = self._id()
        return doc


class Command(BaseCommand):
    help = "Realistic processes (ok and failed), linked errors, logs and recorded shop sessions (local development)."

    def add_arguments(self, parser):
        parser.add_argument("--org", default="pattern")
        parser.add_argument("--force", action="store_true", help="Run even when DEBUG is off.")
        parser.add_argument("--quick", action="store_true", help="A handful of each (for tests).")
        parser.add_argument("--days", type=float, default=7.0, help="Spread the runs over this many days.")
        parser.add_argument(
            "--sessions-only",
            action="store_true",
            help="Only record shop sessions (for the checkouts already stored), no new processes.",
        )

    def handle(self, *args, org, force=False, quick=False, days=7.0, sessions_only=False, **options):
        if not settings.DEBUG and not force:
            raise CommandError("warden_demo_procesos is meant for local development (DEBUG=true). Use --force.")
        organization = Organization.objects.filter(slug=org).first()
        tienda = Project.objects.filter(organization=organization, slug="tienda").first() if organization else None
        web = Project.objects.filter(organization=organization, slug="web").first() if organization else None
        if tienda is None:
            raise CommandError("Falta el proyecto demo «tienda». Corre antes: manage.py warden_demo_full")
        self.rng = random.Random()
        self.now = timezone.now()
        self.days = days
        self.tienda, self.web = tienda, web or tienda
        host = next((h.lstrip(".") for h in settings.ALLOWED_HOSTS if h not in ("*", "")), "localhost")
        self.client = Client(HTTP_HOST=host)
        self.sent = self.runs = self.failed = self.sessions = 0
        ReplaySettings.objects.update_or_create(project=self.tienda, defaults={"enabled": True})

        if sessions_only:
            from performance.models import Transaction

            checkouts = Transaction.objects.filter(project=tienda, name="POST /api/checkout")
            for txn in checkouts.order_by("-start_timestamp")[:80]:
                if self.rng.random() < 0.7:
                    self._session(txn.start_timestamp, txn.trace_id, txn.is_failure or None)
            for _ in range(45):
                self._session(self._when(days), None, None, browse_only=True)
            self.stdout.write(self.style.SUCCESS(f"{self.sessions} sesiones grabadas."))
            return
        for process in PROCESSES:
            count = 3 if quick else process["runs"]
            for i in range(count):
                # The first runs are recent, so the default "24 horas" view is never empty.
                ts = self._when(0.08 if i < 3 else days)
                fail = process["failures"] and (i == 1 or self.rng.random() < process["fail"])
                failure = self.rng.choice(process["failures"]) if fail else None
                trace_id = self._run(process, ts, failure)
                if process.get("replay") and (i < 2 or self.rng.random() < 0.6):
                    self._session(ts, trace_id, failure)
        for i in range(3 if quick else 22):
            self._browser_to_api(self._when(0.08 if i < 2 else days))
        for _ in range(2 if quick else 45):
            self._session(self._when(days), None, None, browse_only=True)
        self.stdout.write(
            self.style.SUCCESS(
                f"Procesos demo: {self.runs} ejecuciones ({self.failed} con error), "
                f"{self.sessions} sesiones grabadas, {self.sent} envelopes."
            )
        )

    # --- envelopes ------------------------------------------------------------------------

    def _post(self, project, items, event_id=None):
        key = project.keys.filter(active=True).first()
        head = {"sent_at": self.now.isoformat(), **({"event_id": event_id} if event_id else {})}
        lines = [json.dumps(head).encode()]
        for header, payload in items:
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            lines.append(json.dumps({**header, "length": len(data)}).encode())
            lines.append(data)
        response = self.client.post(
            f"/api/{project.pk}/envelope/",
            data=b"\n".join(lines) + b"\n",
            content_type="application/x-sentry-envelope",
            HTTP_X_SENTRY_AUTH=f"Sentry sentry_key={key.public_key}, sentry_version=7, sentry_client=warden-demo/1.0",
        )
        if response.status_code != 200:
            raise CommandError(f"Ingest failed ({response.status_code}): {response.content[:200]!r}")
        self.sent += 1

    def _when(self, max_days):
        return self.now - timedelta(seconds=self.rng.uniform(120, max_days * 86400))

    # --- processes ------------------------------------------------------------------------

    def _build(self, steps, parent, t, ctx):
        """Lay the steps one after another from `t` (seconds). Stops at the failing step. Returns the end time."""
        for step in steps:
            if ctx["broken"]:
                break
            span_id = uuid.uuid4().hex[:16]
            desc = step["desc"].format(**ctx["vars"])
            span = {
                "span_id": span_id,
                "parent_span_id": parent,
                "trace_id": ctx["trace_id"],
                "op": step["op"],
                "description": desc,
                "start_timestamp": t,
                "status": "ok",
                "data": dict(step["data"]),
            }
            ctx["spans"].append(span)
            failure = ctx["failure"]
            breaks_here = failure is not None and failure["at"].format(**ctx["vars"]) == desc and not ctx["hit"]
            own = step["ms"] * self.rng.lognormvariate(0, 0.35) / 1000
            if breaks_here:
                ctx["hit"] = True
                if failure["status"] == "deadline_exceeded":
                    own = self.rng.uniform(5.0, 5.2) if "5 s" in failure["value"] else self.rng.uniform(10.0, 10.3)
            end = self._build(step["children"], span_id, t + 0.001, ctx) if step["children"] else t
            end = max(end, t + own) + 0.001
            if step["log"] and not ctx["broken"] and not breaks_here:
                ctx["logs"].append((end, span_id, step["log"][0], step["log"][1].format(**ctx["vars"])))
            if breaks_here:
                ctx["broken"] = True
                ctx["failed_span"] = span_id
                span["status"] = failure["status"]
                for k, (level, body) in enumerate(failure["logs"]):
                    at = end - 0.002 * (len(failure["logs"]) - k)
                    ctx["logs"].append((at, span_id, level, body.format(**ctx["vars"])))
            elif ctx["broken"]:
                span["status"] = "internal_error"  # a parent of the step that broke
            span["timestamp"] = end
            t = end
        return t

    def _run(self, process, ts, failure, project=None, trace_id=None, parent_span=None, start=None):
        project = project or self.tienda
        trace_id = trace_id or uuid.uuid4().hex
        root = uuid.uuid4().hex[:16]
        ctx = {
            "trace_id": trace_id,
            "spans": [],
            "logs": [],
            "failure": failure,
            "hit": False,
            "broken": False,
            "failed_span": None,
            "vars": {"sku": self.rng.choice(SKUS), "n": self.rng.randint(1200, 9800)},
        }
        start = start if start is not None else ts.timestamp()
        end = self._build(process["steps"], root, start + 0.002, ctx) + 0.002
        release = "tienda@2.4.1" if (self.now - ts).days < 2 else "tienda@2.4.0"
        environment = "production" if self.rng.random() < 0.85 else "staging"
        trace_ctx = {
            "trace_id": trace_id,
            "span_id": root,
            "op": process["op"],
            "status": (failure["status"] if failure else "ok"),
        }
        if parent_span:
            trace_ctx["parent_span_id"] = parent_span
        self._post(
            project,
            [
                (
                    {"type": "transaction", "content_type": "application/json"},
                    {
                        "type": "transaction",
                        "event_id": uuid.uuid4().hex,
                        "transaction": process["name"],
                        "platform": "python",
                        "start_timestamp": start,
                        "timestamp": end,
                        "release": release,
                        "environment": environment,
                        "contexts": {"trace": trace_ctx},
                        "spans": ctx["spans"],
                        "tags": {
                            "tienda": str(self.rng.randint(1, 12)),
                            "servidor": self.rng.choice(["web-1", "web-2", "worker-2"]),
                        },
                        "sdk": SDK_PY,
                    },
                )
            ],
        )
        if ctx["logs"]:
            items = [
                {
                    "timestamp": at,
                    "trace_id": trace_id,
                    "span_id": span_id,
                    "level": level,
                    "body": body,
                    "attributes": {
                        "sentry.environment": {"value": environment, "type": "string"},
                        "sentry.release": {"value": release, "type": "string"},
                    },
                }
                for at, span_id, level, body in sorted(ctx["logs"])
            ]
            self._post(
                project,
                [
                    (
                        {
                            "type": "log",
                            "item_count": len(items),
                            "content_type": "application/vnd.sentry.items.log+json",
                        },
                        {"items": items},
                    )
                ],
            )
        self.runs += 1
        if failure:
            self.failed += 1
            self._error(project, process, failure, ctx, end, release, environment)
        return trace_id

    def _error(self, project, process, failure, ctx, end, release, environment):
        v = ctx["vars"]
        module = failure["filename"].replace("/", ".").removesuffix(".py")
        entry = process["name"].split(" ")[-1].strip("/").replace("/", "_").replace(":", "") or "inicio"
        frames = [
            {
                "filename": "celery/app/trace.py" if process["op"] != "http.server" else "django/core/handlers/base.py",
                "function": "trace_task" if process["op"] != "http.server" else "_get_response",
                "lineno": 197,
                "in_app": False,
            },
            {
                "filename": "tienda/procesos.py",
                "module": "tienda.procesos",
                "function": entry,
                "lineno": 58,
                "in_app": True,
                "context_line": f"    resultado = {failure['function']}(datos)",
                "pre_context": [f"def {entry}(datos):", "    registrar_inicio(datos)"],
                "post_context": ["    return resultado"],
            },
            {
                "filename": failure["filename"],
                "module": module,
                "function": failure["function"],
                "lineno": failure["lineno"],
                "in_app": True,
                "context_line": failure["line"],
                "pre_context": failure["pre"],
                "post_context": failure["post"],
                "vars": {"sku": v["sku"], "intento": 2, "pedido_id": v["n"]},
            },
        ]
        event = {
            "event_id": uuid.uuid4().hex,
            "timestamp": end,
            "platform": "python",
            "level": "error",
            "logger": module,
            "transaction": process["name"],
            "release": release,
            "environment": environment,
            "exception": {
                "values": [
                    {
                        "type": failure["type"],
                        "value": failure["value"].format(**v),
                        "module": module,
                        "stacktrace": {"frames": frames},
                        "mechanism": {"type": "generic", "handled": False},
                    }
                ]
            },
            "contexts": {
                "trace": {"trace_id": ctx["trace_id"], "span_id": ctx["failed_span"] or uuid.uuid4().hex[:16]},
                "runtime": {"name": "CPython", "version": "3.13.15"},
            },
            "tags": {"proceso": process["name"], "sku": v["sku"]},
            "breadcrumbs": {
                "values": [
                    {
                        "timestamp": at,
                        "category": "log",
                        "level": "warning" if level == "warn" else level,
                        "message": body,
                    }
                    for at, _, level, body in sorted(ctx["logs"])[-6:]
                ]
            },
            "user": {"id": f"u-{self.rng.randint(1000, 1040)}"},
            "sdk": SDK_PY,
            "server_name": "worker-2" if process["op"] != "http.server" else "web-1",
        }
        self._post(project, [({"type": "event", "content_type": "application/json"}, event)])

    def _browser_to_api(self, ts):
        """A page load in the browser project that calls the API: one trace across two projects."""
        trace_id = uuid.uuid4().hex
        root = uuid.uuid4().hex[:16]
        start = ts.timestamp()
        call_id = uuid.uuid4().hex[:16]
        api = next(p for p in PROCESSES if p["name"] == "GET /api/pedidos/:id")
        self._run(api, ts, None, trace_id=trace_id, parent_span=call_id, start=start + 0.31)
        spans = []
        for op, desc, at, ms in [
            ("browser", "domContentLoaded", 0.02, 180),
            ("resource.script", "/assets/index-4f2a.js", 0.03, 140),
            ("resource.css", "/assets/index-91bc.css", 0.03, 60),
            ("ui.react.render", "PaginaPedido", 0.22, 40),
            ("http.client", "GET /api/pedidos/8123", 0.3, 120),
            ("ui.react.update", "DetallePedido", 0.44, 25),
        ]:
            spans.append(
                {
                    "span_id": call_id if op == "http.client" else uuid.uuid4().hex[:16],
                    "parent_span_id": root,
                    "trace_id": trace_id,
                    "op": op,
                    "description": desc,
                    "start_timestamp": start + at,
                    "timestamp": start + at + ms / 1000,
                    "status": "ok",
                }
            )
        self._post(
            self.web,
            [
                (
                    {"type": "transaction", "content_type": "application/json"},
                    {
                        "type": "transaction",
                        "event_id": uuid.uuid4().hex,
                        "transaction": "/pedidos/:id",
                        "platform": "javascript",
                        "start_timestamp": start,
                        "timestamp": start + 0.52,
                        "release": "web@2.4.1",
                        "environment": "production",
                        "contexts": {
                            "trace": {"trace_id": trace_id, "span_id": root, "op": "pageload", "status": "ok"}
                        },
                        "spans": spans,
                        "sdk": SDK_JS,
                    },
                )
            ],
        )
        self.runs += 1

    # --- recorded sessions ----------------------------------------------------------------

    def _session(self, ts, trace_id, failure, browse_only=False):
        """A visit to the shop as a session replay. With `trace_id`, it ends in the checkout that made that trace."""
        rng = self.rng
        device = rng.choices(["desktop", "tablet", "mobile"], [0.62, 0.1, 0.28])[0]
        vw, vh = {"desktop": rng.choice([(1280, 800), (1440, 900)]), "tablet": (820, 1180), "mobile": (390, 844)}[
            device
        ]
        paths = ["/", "/producto/1042"] if browse_only else ["/", "/producto/1042", "/carrito", "/checkout"]
        if browse_only and rng.random() < 0.5:
            paths = paths[:1]
        if browse_only and rng.random() < 0.3:
            paths.append("/carrito")
        end_ms = ts.timestamp() * 1000
        t = end_ms - len(paths) * 14_000 - 4000
        start_ms = t
        events = [
            {"type": 0, "data": {}, "timestamp": t},
            {
                "type": 5,
                "timestamp": t,
                "data": {
                    "tag": "options",
                    "payload": {"maskAllText": True, "maskAllInputs": True, "blockAllMedia": True},
                },
            },
            {"type": 1, "data": {}, "timestamp": t + 10},
        ]
        pos = [vw * 0.5, vh * 0.4]
        base = "https://tienda.example.com"
        for index, path in enumerate(paths):
            height, items = PAGES[path]
            t += 400
            if index:
                events.append(
                    {
                        "type": 5,
                        "timestamp": t,
                        "data": {
                            "tag": "breadcrumb",
                            "payload": {
                                "timestamp": t / 1000,
                                "type": "default",
                                "category": "navigation",
                                "data": {"from": paths[index - 1], "to": path},
                            },
                        },
                    }
                )
            events.append({"type": 4, "timestamp": t, "data": {"href": base + path, "width": vw, "height": vh}})
            doc = Dom().page(path)  # page scroll events point at the document node
            events.append(
                {
                    "type": 2,
                    "timestamp": t + 5,
                    "data": {"node": doc, "initialOffset": {"left": 0, "top": 0}},
                }
            )
            scroll = 0
            last = index == len(paths) - 1
            clickable = [i for i in items if i[1]]
            # How far this person reads: most stop early, a few reach the end.
            reach = min(height - vh, max(0, int(rng.betavariate(1.3, 2.4) * (height - vh)))) if height > vh else 0
            targets = []
            if path == "/checkout" and not browse_only:
                targets = [i for i in clickable if i[1].startswith("input")][: rng.randint(3, 5)]
                targets.append(next(i for i in clickable if i[1] == "button#pagar"))
            elif last or browse_only:
                targets = rng.sample(clickable, k=min(len(clickable), rng.randint(1, 3)))
            else:
                goal = {"/": "a.producto[data-pos=1]", "/producto/1042": "button#agregar", "/carrito": "a#ir-a-pagar"}[
                    path
                ]
                extra = rng.sample(clickable, k=min(len(clickable), rng.randint(0, 2)))
                targets = extra + [next(i for i in clickable if i[1] == goal)]
            if reach and rng.random() < 0.8:
                steps = rng.randint(2, 5)
                for k in range(1, steps + 1):
                    t += rng.randint(500, 1400)
                    scroll = int(reach * k / steps)
                    events.append(
                        {"type": 3, "timestamp": t, "data": {"source": 3, "id": doc["id"], "x": 0, "y": scroll}}
                    )
            for cls, selector, left, top, width, _ in targets:
                x = (left + width * rng.uniform(0.2, 0.8)) / 100 * vw
                y_page = top + HEIGHTS.get(cls, 30) * rng.uniform(0.25, 0.75)
                if not scroll <= y_page <= scroll + vh - 20:
                    scroll = max(0, min(height - vh, int(y_page - vh * rng.uniform(0.3, 0.6))))
                    t += rng.randint(400, 900)
                    events.append(
                        {"type": 3, "timestamp": t, "data": {"source": 3, "id": doc["id"], "x": 0, "y": scroll}}
                    )
                y = y_page - scroll
                # The pointer travels to the element in a few sampled positions.
                hops = rng.randint(3, 6)
                positions = []
                for k in range(1, hops + 1):
                    f = k / hops
                    positions.append(
                        {
                            "x": int(pos[0] + (x - pos[0]) * f + rng.uniform(-14, 14) * (1 - f)),
                            "y": int(pos[1] + (y - pos[1]) * f + rng.uniform(-14, 14) * (1 - f)),
                            "id": 1,
                            "timeOffset": -(hops - k) * 220,
                        }
                    )
                t += hops * 220 + rng.randint(100, 500)
                pos = [x, y]
                if device == "desktop":
                    events.append({"type": 3, "timestamp": t, "data": {"source": 1, "positions": positions}})
                rage = selector == "button#pagar" and failure is not None and rng.random() < 0.8
                rage = rage or (selector in ("a.guia-tallas", "details.faq") and rng.random() < 0.35)
                for k in range(rng.randint(3, 5) if rage else 1):
                    t += rng.randint(140, 260) if k else rng.randint(150, 400)
                    cx, cy = int(x + rng.uniform(-4, 4)), int(y + rng.uniform(-4, 4))
                    events.append(
                        {"type": 3, "timestamp": t, "data": {"source": 2, "type": 2, "id": 1, "x": cx, "y": cy}}
                    )
                    events.append(
                        {
                            "type": 5,
                            "timestamp": t,
                            "data": {
                                "tag": "breadcrumb",
                                "payload": {
                                    "timestamp": t / 1000,
                                    "type": "default",
                                    "category": "ui.click",
                                    "message": selector,
                                    "data": {"nodeId": 1},
                                },
                            },
                        }
                    )
                t += rng.randint(500, 1600)
        replay_id = uuid.uuid4().hex
        header = {
            "type": "replay_event",
            "replay_start_timestamp": start_ms / 1000,
            "timestamp": max(t, end_ms) / 1000,
            "error_ids": [],
            "trace_ids": [trace_id] if trace_id else [],
            "urls": [base + p for p in paths],
            "replay_id": replay_id,
            "segment_id": 0,
            "replay_type": "session",
            "request": {
                "url": base + paths[0],
                "headers": {
                    "User-Agent": {
                        "desktop": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
                        "tablet": "Mozilla/5.0 (iPad; CPU OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
                        "mobile": "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Mobile Safari/537.36",
                    }[device]
                },
            },
            "event_id": replay_id,
            "environment": "production",
            "release": "tienda@2.4.1",
            "sdk": {"name": "sentry.javascript.browser", "version": "11.7.0"},
            "user": {"id": f"u-{rng.randint(1000, 1040)}"},
            "platform": "javascript",
        }
        recording = json.dumps({"segment_id": 0}).encode() + b"\n" + json.dumps(events).encode()
        self._post(
            self.tienda,
            [({"type": "replay_event"}, header), ({"type": "replay_recording"}, recording)],
            event_id=replay_id,
        )
        self.sessions += 1
