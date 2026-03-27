import os
from pathlib import Path
import duckdb
import httpx
import json


class Recommender:
    def __init__(self):
        # Detect data directory relative to workspace root
        base = Path.cwd() / "hackathon_aga" / "hackathon_aga" / "02_datos"
        self.sales_csv = str((base / "ventas_ags.csv"))
        self.clients_csv = str((base / "clientes_ags.csv"))
        self.products_csv = str((base / "productos.csv"))

        self.con = duckdb.connect(database=':memory:')

    def _client_info(self, cliente_id: str):
        q = f"""
        SELECT * FROM '{self.clients_csv}' c
        WHERE "Cliente [Dirección]" = '{cliente_id}'
        LIMIT 1
        """
        res = self.con.execute(q).fetchall()
        return dict(res[0]) if res else None

    def _client_history(self, cliente_id: str, limit: int = 50):
        q = f"""
        SELECT v.FECHA_TRANSACCION, v.CTECLI_CODIGO_K, v.COD_PRODUCTO, p."Productos.NOM_PROD" as NOM_PROD, v.CAJA_LIQ
        FROM '{self.sales_csv}' v
        JOIN '{self.products_csv}' p ON v.COD_PRODUCTO = p.COD_PRODUCTO
        WHERE v.CTECLI_CODIGO_K = '{cliente_id}'
        ORDER BY v.FECHA_TRANSACCION DESC
        LIMIT {limit}
        """
        df = self.con.execute(q).fetchdf()
        return df.to_dict(orient='records') if not df.empty else []

    def _top_products_not_bought(self, cliente_id: str, limit: int = 3):
        q = f"""
        SELECT p.COD_PRODUCTO, p."Productos.NOM_PROD", SUM(COALESCE(v.CAJA_LIQ,0)) as total_cajas
        FROM '{self.sales_csv}' v
        JOIN '{self.products_csv}' p ON v.COD_PRODUCTO = p.COD_PRODUCTO
        WHERE v.CTECLI_CODIGO_K != '{cliente_id}'
        GROUP BY p.COD_PRODUCTO, p."Productos.NOM_PROD"
        ORDER BY total_cajas DESC
        LIMIT {limit}
        """
        df = self.con.execute(q).fetchdf()
        return df.to_dict(orient='records') if not df.empty else []

    def _up_sell_suggestion(self, cliente_id: str):
        # Simple heuristic: if client buys small presentations (<1000 ml), suggest a larger of same line
        q = f"""
        SELECT p.COD_PRODUCTO, p."Productos.NOM_PROD", p."Productos.PRESENTACION"
        FROM '{self.sales_csv}' v
        JOIN '{self.products_csv}' p ON v.COD_PRODUCTO = p.COD_PRODUCTO
        WHERE v.CTECLI_CODIGO_K = '{cliente_id}'
        ORDER BY v.FECHA_TRANSACCION DESC
        LIMIT 10
        """
        df = self.con.execute(q).fetchdf()
        if df.empty:
            return None
        # pick last bought product
        last = df.iloc[0]
        try:
            pres = int(last.get('Productos.PRESENTACION', 0))
        except Exception:
            pres = 0

        if pres >= 1500:
            return None

        # find a product in same line with larger presentation
        q2 = f"""
        SELECT p.COD_PRODUCTO, p."Productos.NOM_PROD", p."Productos.PRESENTACION"
        FROM '{self.products_csv}' p
        WHERE p."Productos.LINEA" = (SELECT p2."Productos.LINEA" FROM '{self.products_csv}' p2 WHERE p2.COD_PRODUCTO = '{last.COD_PRODUCTO}' LIMIT 1)
          AND p."Productos.PRESENTACION" > {pres}
        ORDER BY p."Productos.PRESENTACION" ASC
        LIMIT 1
        """
        res = self.con.execute(q2).fetchdf()
        return dict(res.iloc[0]) if not res.empty else None

    def _get_weather(self, lat, lon):
        try:
            url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current_weather=true"
            r = httpx.get(url, timeout=10)
            if r.status_code == 200:
                return r.json().get('current_weather', {})
        except Exception:
            return {}
        return {}

    def _gen_argument(self, producto: str, razon: str, cliente_info: dict, context: dict):
        """Try to generate a short sales argument using OpenAI if API key provided, otherwise fallback template."""
        api_key = os.getenv('OPENAI_API_KEY') or os.getenv('OPENAI_API')
        if not api_key:
            # fallback simple template
            return f"Recomendamos {producto}: {razon}. Basado en el historial del cliente y el contexto local."

        # Use OpenAI Chat endpoint if key exists (simple, minimal implementation)
        try:
            payload = {
                "model": "gpt-3.5-turbo",
                "messages": [
                    {"role": "system", "content": "Eres un asistente que genera argumentos de venta cortos y persuasivos."},
                    {"role": "user", "content": f"Cliente: {cliente_info.get('DENOMINACIO_COMERCIAL_DIR', '')}\nProducto: {producto}\nRazon: {razon}\nContexto: {json.dumps(context)}\nTarea: Escribe 2-3 oraciones como argumento de venta."}
                ],
                "max_tokens": 120
            }
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            r = httpx.post("https://api.openai.com/v1/chat/completions", json=payload, headers=headers, timeout=15)
            if r.status_code == 200:
                data = r.json()
                return data['choices'][0]['message']['content'].strip()
        except Exception:
            pass
        return f"Recomendamos {producto}: {razon}."

    def recommend(self, cliente_id: str, use_gen: bool = False):
        # basic flow
        client = self._client_info(cliente_id)
        if not client:
            return None

        history = self._client_history(cliente_id)
        bought_products = {h['COD_PRODUCTO'] for h in history}

        recommendations = []

        # Cross-sell: popular products not bought by this client
        for p in self._top_products_not_bought(cliente_id, limit=5):
            if p['COD_PRODUCTO'] in bought_products:
                continue
            recommendations.append({
                "producto": p['Productos.NOM_PROD'] if 'Productos.NOM_PROD' in p else p.get('NOM_PROD') or p.get('Productos.NOM_PROD'),
                "razon": "Cross-selling: producto popular en zona que el cliente no ha comprado",
                "prioridad": "alta"
            })
            if len(recommendations) >= 2:
                break

        # Up-sell
        up = self._up_sell_suggestion(cliente_id)
        if up:
            recommendations.append({
                "producto": up.get('Productos.NOM_PROD') or up.get('NOM_PROD') or up.get('Productos.NOM_PROD'),
                "razon": "Up-selling: sugerir presentación mayor a la que compra actualmente",
                "prioridad": "media"
            })

        # Contexto externo: clima
        lat = client.get('LATITUD') if client else None
        lon = client.get('LONGITUD') if client else None
        context = {}
        if lat and lon:
            weather = self._get_weather(lat, lon)
            if weather:
                context['temperatura_actual'] = f"{weather.get('temperature')}"
                context['weather'] = weather

        # Optionally generate argument with GenAI
        if use_gen:
            for r in recommendations:
                r['argumento_venta'] = self._gen_argument(r['producto'], r['razon'], client or {}, context)

        result = {
            "cliente_id": cliente_id,
            "cliente_nombre": client.get('DENOMINACIO_COMERCIAL_DIR') if client else None,
            "recomendaciones": recommendations,
            "contexto_externo": context
        }

        return result
