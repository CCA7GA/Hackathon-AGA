import json
import os
import re
import unicodedata
from typing import Any
from urllib.parse import quote_plus

import httpx
from sqlalchemy import create_engine, inspect, text


class Recommender:
    def __init__(self):
        connection_string = os.getenv("CONNECTION_STRING")
        if not connection_string:
            raise ValueError("Missing CONNECTION_STRING in environment variables")

        encoded_connection_string = quote_plus(connection_string)
        self.database_engine = create_engine(
            f"mssql+pyodbc:///?odbc_connect={encoded_connection_string}",
            fast_executemany=True,
        )

        self._configure_data_model()

    def _configure_data_model(self) -> None:
        self.sales_table_name = self._resolve_table_name(["ventas_ags", "ventas_ags_id"])
        self.customers_table_name = self._resolve_table_name(["clientes_ags", "clientes_ags_id"])
        self.products_table_name = self._resolve_table_name(["productos", "productos_ags", "productos_ags_id"])

        sales_column_names = self._get_table_column_names(self.sales_table_name)
        customer_column_names = self._get_table_column_names(self.customers_table_name)
        product_column_names = self._get_table_column_names(self.products_table_name)

        self.customer_id_column_name = self._find_column_by_tokens(customer_column_names, ["cliente", "direccion"])
        self.customer_surrogate_id_column_name = self._find_exact_column_name(customer_column_names, "id")
        self.customer_name_column_name = self._find_column_by_tokens(customer_column_names, ["denominacio", "comercial"], optional=True)
        self.customer_latitude_column_name = self._find_column_by_tokens(customer_column_names, ["latitud"], optional=True)
        self.customer_longitude_column_name = self._find_column_by_tokens(customer_column_names, ["longitud"], optional=True)
        self.customer_channel_column_name = self._find_column_by_tokens(customer_column_names, ["canal", "cliente"], optional=True)
        self.customer_subchannel_column_name = self._find_column_by_tokens(customer_column_names, ["subcanal"], optional=True)

        self.sales_customer_id_column_name = self._find_column_by_tokens(sales_column_names, ["ctecli", "codigo"])
        self.sales_product_id_column_name = self._find_column_by_tokens(sales_column_names, ["cod", "produc"])
        self.sales_delivered_boxes_column_name = self._find_column_by_tokens(sales_column_names, ["caja", "liq"], optional=True)

        self.product_id_column_name = self._find_column_by_tokens(product_column_names, ["cod", "produc"])
        self.product_name_column_name = self._find_column_by_tokens(product_column_names, ["nom", "prod"])
        self.product_line_column_name = self._find_column_by_tokens(product_column_names, ["linea"])
        self.product_brand_column_name = self._find_column_by_tokens(product_column_names, ["marca"], optional=True)
        self.product_size_milliliters_column_name = self._find_column_by_tokens(product_column_names, ["presentacion"], optional=True)

    @staticmethod
    def _normalize_text_for_matching(raw_text: str) -> str:
        normalized_text = unicodedata.normalize("NFKD", str(raw_text))
        normalized_text = normalized_text.encode("ascii", "ignore").decode("ascii")
        normalized_text = normalized_text.lower()
        return re.sub(r"[^a-z0-9]+", "", normalized_text)

    @staticmethod
    def _quote_identifier(column_or_table_name: str) -> str:
        return f"[{column_or_table_name.replace(']', ']]')}]"

    def _resolve_table_name(self, candidate_table_names: list[str]) -> str:
        inspector = inspect(self.database_engine)
        existing_table_names = [name for name in candidate_table_names if inspector.has_table(name)]
        if not existing_table_names:
            raise ValueError(f"None of these tables were found: {candidate_table_names}")

        table_with_row_counts = []
        for table_name in existing_table_names:
            row_count_query = text(f"SELECT COUNT_BIG(1) AS total_rows FROM {self._quote_identifier(table_name)}")
            with self.database_engine.connect() as connection:
                total_rows = int(connection.execute(row_count_query).scalar() or 0)
            table_with_row_counts.append((table_name, total_rows))

        table_with_row_counts.sort(key=lambda item: item[1], reverse=True)
        return table_with_row_counts[0][0]

    def _get_table_column_names(self, table_name: str) -> list[str]:
        query = text(
            """
            SELECT COLUMN_NAME
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_NAME = :table_name
            ORDER BY ORDINAL_POSITION
            """
        )
        with self.database_engine.connect() as connection:
            rows = connection.execute(query, {"table_name": table_name}).fetchall()
        return [row[0] for row in rows]

    def _find_column_by_tokens(self, available_column_names: list[str], required_tokens: list[str], optional: bool = False) -> str | None:
        normalized_columns = [
            (column_name, self._normalize_text_for_matching(column_name))
            for column_name in available_column_names
        ]
        normalized_required_tokens = [self._normalize_text_for_matching(token) for token in required_tokens]

        for original_column_name, normalized_column_name in normalized_columns:
            if all(token in normalized_column_name for token in normalized_required_tokens):
                return original_column_name

        if optional:
            return None

        raise ValueError(f"Column not found for tokens: {required_tokens}")

    def _find_exact_column_name(self, available_column_names: list[str], expected_name: str) -> str | None:
        for column_name in available_column_names:
            if column_name.strip().lower() == expected_name.strip().lower():
                return column_name
        return None

    def _fetch_rows(self, query: str, parameters: dict[str, Any]) -> list[dict[str, Any]]:
        with self.database_engine.connect() as connection:
            result = connection.execute(text(query), parameters)
            return [dict(row) for row in result.mappings().all()]

    def _get_sales_volume_expression(self, sales_table_alias: str = "sales_table") -> str:
        if self.sales_delivered_boxes_column_name:
            delivered_boxes_column = self._quote_identifier(self.sales_delivered_boxes_column_name)
            return f"SUM(COALESCE(TRY_CAST({sales_table_alias}.{delivered_boxes_column} AS FLOAT), 0))"
        return "COUNT_BIG(1)"

    def _get_customer_record(self, customer_id: str) -> dict[str, Any] | None:
        customer_table = self._quote_identifier(self.customers_table_name)
        customer_id_column = self._quote_identifier(self.customer_id_column_name)
        query_parameters: dict[str, Any] = {"customer_id": customer_id}
        where_clause = f"customer_table.{customer_id_column} = :customer_id"

        if self.customer_surrogate_id_column_name and str(customer_id).isdigit():
            surrogate_id_column = self._quote_identifier(self.customer_surrogate_id_column_name)
            where_clause += f" OR customer_table.{surrogate_id_column} = :surrogate_id"
            query_parameters["surrogate_id"] = int(customer_id)

        query = f'''
        SELECT TOP 1 *
        FROM {customer_table} AS customer_table
        WHERE {where_clause}
        '''
        rows = self._fetch_rows(query, query_parameters)
        return rows[0] if rows else None

    def _get_customer_purchase_history(self, customer_id: str, maximum_products: int = 30) -> list[dict[str, Any]]:
        sales_table = self._quote_identifier(self.sales_table_name)
        products_table = self._quote_identifier(self.products_table_name)

        sales_customer_id_column = self._quote_identifier(self.sales_customer_id_column_name)
        sales_product_id_column = self._quote_identifier(self.sales_product_id_column_name)

        product_id_column = self._quote_identifier(self.product_id_column_name)
        product_name_column = self._quote_identifier(self.product_name_column_name)
        product_line_column = self._quote_identifier(self.product_line_column_name)

        product_brand_column_sql = self._quote_identifier(self.product_brand_column_name) if self.product_brand_column_name else "NULL"
        product_size_column_sql = (
            self._quote_identifier(self.product_size_milliliters_column_name)
            if self.product_size_milliliters_column_name
            else "NULL"
        )
        sales_volume_expression = self._get_sales_volume_expression("sales_table")

        query = f'''
        SELECT TOP ({maximum_products})
            sales_table.{sales_product_id_column} AS product_id,
            products_table.{product_name_column} AS product_name,
            products_table.{product_brand_column_sql} AS brand_name,
            products_table.{product_line_column} AS product_line,
            products_table.{product_size_column_sql} AS product_size_milliliters,
            {sales_volume_expression} AS delivered_boxes
        FROM {sales_table} AS sales_table
        JOIN {products_table} AS products_table
            ON sales_table.{sales_product_id_column} = products_table.{product_id_column}
        WHERE sales_table.{sales_customer_id_column} = :customer_id
        GROUP BY
            sales_table.{sales_product_id_column},
            products_table.{product_name_column},
            products_table.{product_brand_column_sql},
            products_table.{product_line_column},
            products_table.{product_size_column_sql}
        ORDER BY delivered_boxes DESC
        '''
        return self._fetch_rows(query, {"customer_id": customer_id})

    def _build_cross_sell_recommendations(
        self,
        customer_id: str,
        customer_channel: str | None,
        customer_subchannel: str | None,
        maximum_recommendations: int = 2,
    ) -> list[dict[str, Any]]:
        sales_table = self._quote_identifier(self.sales_table_name)
        customers_table = self._quote_identifier(self.customers_table_name)
        products_table = self._quote_identifier(self.products_table_name)

        sales_customer_id_column = self._quote_identifier(self.sales_customer_id_column_name)
        sales_product_id_column = self._quote_identifier(self.sales_product_id_column_name)

        customer_id_column = self._quote_identifier(self.customer_id_column_name)
        product_id_column = self._quote_identifier(self.product_id_column_name)
        product_name_column = self._quote_identifier(self.product_name_column_name)

        where_conditions = []
        query_parameters: dict[str, Any] = {"customer_id": customer_id}

        if self.customer_channel_column_name and customer_channel:
            channel_column = self._quote_identifier(self.customer_channel_column_name)
            where_conditions.append(f"customer_table.{channel_column} = :customer_channel")
            query_parameters["customer_channel"] = customer_channel

        if self.customer_subchannel_column_name and customer_subchannel:
            subchannel_column = self._quote_identifier(self.customer_subchannel_column_name)
            where_conditions.append(f"customer_table.{subchannel_column} = :customer_subchannel")
            query_parameters["customer_subchannel"] = customer_subchannel

        customer_filter_sql = " AND ".join(where_conditions) if where_conditions else "1=1"
        sales_volume_expression = self._get_sales_volume_expression("sales_table")

        query = f'''
        WITH purchased_products AS (
            SELECT DISTINCT sales_table.{sales_product_id_column} AS product_id
            FROM {sales_table} AS sales_table
            WHERE sales_table.{sales_customer_id_column} = :customer_id
        ),
        peer_product_sales AS (
            SELECT
                sales_table.{sales_product_id_column} AS product_id,
                {sales_volume_expression} AS total_delivered_boxes
            FROM {sales_table} AS sales_table
            JOIN {customers_table} AS customer_table
                ON sales_table.{sales_customer_id_column} = customer_table.{customer_id_column}
            WHERE {customer_filter_sql}
            GROUP BY sales_table.{sales_product_id_column}
        )
        SELECT TOP ({maximum_recommendations})
            products_table.{product_name_column} AS product_name,
            peer_product_sales.total_delivered_boxes
        FROM peer_product_sales
        JOIN {products_table} AS products_table
            ON peer_product_sales.product_id = products_table.{product_id_column}
        LEFT JOIN purchased_products
            ON peer_product_sales.product_id = purchased_products.product_id
        WHERE purchased_products.product_id IS NULL
        ORDER BY peer_product_sales.total_delivered_boxes DESC
        '''

        recommendation_rows = self._fetch_rows(query, query_parameters)

        recommendations = []
        for recommendation_row in recommendation_rows:
            recommendations.append(
                {
                    "product": recommendation_row["product_name"],
                    "reason": "Cross-sell: high-performing product in similar stores not purchased by this customer",
                    "priority": "high",
                }
            )
        return recommendations

    def _build_up_sell_recommendation(self, purchase_history: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not purchase_history or not self.product_brand_column_name or not self.product_size_milliliters_column_name:
            return None

        top_product_record = purchase_history[0]
        current_brand_name = top_product_record.get("brand_name")
        current_product_line = top_product_record.get("product_line")
        current_size_milliliters = top_product_record.get("product_size_milliliters") or 0

        if current_brand_name is None or current_product_line is None:
            return None

        try:
            current_size_milliliters = int(current_size_milliliters)
        except Exception:
            current_size_milliliters = 0

        products_table = self._quote_identifier(self.products_table_name)
        product_name_column = self._quote_identifier(self.product_name_column_name)
        product_brand_column = self._quote_identifier(self.product_brand_column_name)
        product_line_column = self._quote_identifier(self.product_line_column_name)
        product_size_column = self._quote_identifier(self.product_size_milliliters_column_name)

        query = f'''
        SELECT TOP 1
            {product_name_column} AS product_name,
            {product_size_column} AS product_size_milliliters
        FROM {products_table}
        WHERE {product_brand_column} = :brand_name
          AND {product_line_column} = :product_line
          AND TRY_CAST({product_size_column} AS FLOAT) > :current_size_milliliters
        ORDER BY TRY_CAST({product_size_column} AS FLOAT) ASC
        '''
        rows = self._fetch_rows(
            query,
            {
                "brand_name": current_brand_name,
                "product_line": current_product_line,
                "current_size_milliliters": current_size_milliliters,
            },
        )

        if not rows:
            return None

        suggested_product_record = rows[0]
        suggested_size = int(float(suggested_product_record.get("product_size_milliliters") or current_size_milliliters))

        return {
            "product": suggested_product_record["product_name"],
            "reason": (
                "Up-sell: customer currently buys "
                f"{current_size_milliliters}ml, suggested larger format ({suggested_size}ml)"
            ),
            "priority": "medium",
        }

    def _build_gap_filling_recommendation(self, customer_id: str) -> dict[str, Any] | None:
        sales_table = self._quote_identifier(self.sales_table_name)
        products_table = self._quote_identifier(self.products_table_name)

        sales_customer_id_column = self._quote_identifier(self.sales_customer_id_column_name)
        sales_product_id_column = self._quote_identifier(self.sales_product_id_column_name)

        product_id_column = self._quote_identifier(self.product_id_column_name)
        product_name_column = self._quote_identifier(self.product_name_column_name)
        product_line_column = self._quote_identifier(self.product_line_column_name)

        sales_volume_expression = self._get_sales_volume_expression("sales_table")

        query = f'''
        WITH customer_product_lines AS (
            SELECT DISTINCT products_table.{product_line_column} AS product_line
            FROM {sales_table} AS sales_table
            JOIN {products_table} AS products_table
                ON sales_table.{sales_product_id_column} = products_table.{product_id_column}
            WHERE sales_table.{sales_customer_id_column} = :customer_id
        ),
        global_line_popularity AS (
            SELECT
                products_table.{product_line_column} AS product_line,
                {sales_volume_expression} AS total_delivered_boxes
            FROM {sales_table} AS sales_table
            JOIN {products_table} AS products_table
                ON sales_table.{sales_product_id_column} = products_table.{product_id_column}
            GROUP BY products_table.{product_line_column}
        ),
        best_product_per_line AS (
            SELECT
                products_table.{product_name_column} AS product_name,
                products_table.{product_line_column} AS product_line,
                {sales_volume_expression} AS total_delivered_boxes
            FROM {sales_table} AS sales_table
            JOIN {products_table} AS products_table
                ON sales_table.{sales_product_id_column} = products_table.{product_id_column}
            GROUP BY products_table.{product_name_column}, products_table.{product_line_column}
        )
        SELECT TOP 1
            best_product_per_line.product_name,
            best_product_per_line.product_line
        FROM best_product_per_line
        JOIN global_line_popularity
            ON global_line_popularity.product_line = best_product_per_line.product_line
        LEFT JOIN customer_product_lines
            ON customer_product_lines.product_line = best_product_per_line.product_line
        WHERE customer_product_lines.product_line IS NULL
        ORDER BY global_line_popularity.total_delivered_boxes DESC, best_product_per_line.total_delivered_boxes DESC
        '''

        rows = self._fetch_rows(query, {"customer_id": customer_id})
        if not rows:
            return None

        recommendation_row = rows[0]
        return {
            "product": recommendation_row["product_name"],
            "reason": (
                "Gap-filling: customer does not buy product line "
                f"'{recommendation_row['product_line']}', but it shows high demand"
            ),
            "priority": "medium",
        }

    def _get_current_weather(self, latitude: float, longitude: float) -> dict[str, Any]:
        try:
            weather_url = (
                "https://api.open-meteo.com/v1/forecast"
                f"?latitude={latitude}&longitude={longitude}&current_weather=true"
            )
            weather_response = httpx.get(weather_url, timeout=8)
            if weather_response.status_code == 200:
                return weather_response.json().get("current_weather", {})
        except Exception:
            return {}
        return {}

    def _get_nearby_pharmacy_count(self, latitude: float, longitude: float, radius_meters: int = 1500) -> int | None:
        overpass_query = f"""
        [out:json][timeout:15];
        node["amenity"="pharmacy"](around:{radius_meters},{latitude},{longitude});
        out count;
        """
        try:
            overpass_response = httpx.post(
                "https://overpass-api.de/api/interpreter",
                data={"data": overpass_query},
                timeout=10,
            )
            if overpass_response.status_code != 200:
                return None
            response_payload = overpass_response.json()
            response_elements = response_payload.get("elements", [])
            if not response_elements:
                return 0
            response_tags = response_elements[0].get("tags", {})
            total_count = response_tags.get("total")
            return int(total_count) if total_count is not None else None
        except Exception:
            return None

    def _build_external_context(self, customer_record: dict[str, Any]) -> dict[str, Any]:
        external_context: dict[str, Any] = {}

        if not self.customer_latitude_column_name or not self.customer_longitude_column_name:
            return external_context

        customer_latitude = customer_record.get(self.customer_latitude_column_name)
        customer_longitude = customer_record.get(self.customer_longitude_column_name)

        if customer_latitude is None or customer_longitude is None:
            return external_context

        try:
            latitude_value = float(customer_latitude)
            longitude_value = float(customer_longitude)
        except Exception:
            return external_context

        weather_data = self._get_current_weather(latitude_value, longitude_value)
        if weather_data:
            current_temperature = weather_data.get("temperature")
            if current_temperature is not None:
                external_context["current_temperature"] = f"{current_temperature}C"

        nearby_pharmacy_count = self._get_nearby_pharmacy_count(latitude_value, longitude_value)
        if nearby_pharmacy_count is not None:
            external_context["nearby_pharmacies"] = nearby_pharmacy_count

        current_temperature = weather_data.get("temperature") if weather_data else None
        if current_temperature is not None and nearby_pharmacy_count is not None:
            if current_temperature >= 30 and nearby_pharmacy_count >= 5:
                external_context["insight"] = "High competition and hot weather: prioritize high-rotation cold beverages"
            elif current_temperature >= 30:
                external_context["insight"] = "Hot weather: opportunity for personal-size cold beverages"
            elif nearby_pharmacy_count >= 5:
                external_context["insight"] = "High area competition: broaden assortment to differentiate"

        return external_context

    def _generate_sales_argument(
        self,
        recommended_product_name: str,
        recommendation_reason: str,
        customer_record: dict[str, Any],
        external_context: dict[str, Any],
    ) -> str:
        openai_api_key = os.getenv("OPENAI_API_KEY") or os.getenv("OPENAI_API")
        if not openai_api_key:
            return f"We recommend {recommended_product_name} because {recommendation_reason.lower()}."

        openai_model_name = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        prompt_text = (
            f"Customer: {customer_record.get(self.customer_name_column_name or '', 'N/A')}\n"
            f"Channel: {customer_record.get(self.customer_channel_column_name or '', 'N/A')}\n"
            f"Subchannel: {customer_record.get(self.customer_subchannel_column_name or '', 'N/A')}\n"
            f"Recommended product: {recommended_product_name}\n"
            f"Reason: {recommendation_reason}\n"
            f"External context: {json.dumps(external_context, ensure_ascii=True)}\n"
            "Task: Write a persuasive 2-3 sentence sales argument in English."
        )

        request_payload = {
            "model": openai_model_name,
            "messages": [
                {"role": "system", "content": "You are a B2B beverage sales advisor."},
                {"role": "user", "content": prompt_text},
            ],
            "temperature": 0.5,
            "max_tokens": 140,
        }
        request_headers = {
            "Authorization": f"Bearer {openai_api_key}",
            "Content-Type": "application/json",
        }

        try:
            completion_response = httpx.post(
                "https://api.openai.com/v1/chat/completions",
                json=request_payload,
                headers=request_headers,
                timeout=15,
            )
            if completion_response.status_code == 200:
                generated_text = completion_response.json()["choices"][0]["message"]["content"]
                return generated_text.strip()
        except Exception:
            pass

        return f"We recommend {recommended_product_name} because {recommendation_reason.lower()}."

    def recommend(self, customer_id: str, use_generative_ai: bool = False) -> dict[str, Any] | None:
        customer_record = self._get_customer_record(customer_id)
        if not customer_record:
            return None

        resolved_customer_id = str(customer_record.get(self.customer_id_column_name) or customer_id)

        customer_purchase_history = self._get_customer_purchase_history(resolved_customer_id)

        customer_channel = customer_record.get(self.customer_channel_column_name) if self.customer_channel_column_name else None
        customer_subchannel = customer_record.get(self.customer_subchannel_column_name) if self.customer_subchannel_column_name else None

        recommendation_candidates: list[dict[str, Any]] = []
        recommendation_candidates.extend(
            self._build_cross_sell_recommendations(
                resolved_customer_id,
                customer_channel,
                customer_subchannel,
                maximum_recommendations=2,
            )
        )

        up_sell_recommendation = self._build_up_sell_recommendation(customer_purchase_history)
        if up_sell_recommendation:
            recommendation_candidates.append(up_sell_recommendation)

        gap_filling_recommendation = self._build_gap_filling_recommendation(resolved_customer_id)
        if gap_filling_recommendation:
            recommendation_candidates.append(gap_filling_recommendation)

        deduplicated_recommendations = []
        added_product_names = set()
        for recommendation in recommendation_candidates:
            product_name = recommendation["product"]
            if product_name in added_product_names:
                continue
            added_product_names.add(product_name)
            deduplicated_recommendations.append(recommendation)

        external_context = self._build_external_context(customer_record)

        if use_generative_ai:
            for recommendation in deduplicated_recommendations:
                recommendation["sales_argument"] = self._generate_sales_argument(
                    recommendation["product"],
                    recommendation["reason"],
                    customer_record,
                    external_context,
                )

        return {
            "customer_id": resolved_customer_id,
            "requested_customer_id": customer_id,
            "customer_name": customer_record.get(self.customer_name_column_name) if self.customer_name_column_name else customer_id,
            "recommendations": deduplicated_recommendations[:5],
            "external_context": external_context,
        }
