# Hackathon-AGA

## Cargar CSVs a Azure SQL

1. Configura tu `.env` con:

```env
CONNECTION_STRING=Driver={ODBC Driver 18 for SQL Server};Server=tcp:<server>.database.windows.net,1433;Database=<db>;Uid=<user>;Pwd=<password>;Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30;
```

Opcional:

```env
DATA_DIR=hackathon_aga/hackathon_aga/02_datos
CLEAR_BEFORE_LOAD=true
```

2. Instala dependencias:

```bash
pip install -r requirements.txt
```

3. Ejecuta la carga:

```bash
python scripts/load_csv_to_azure_sql.py
```

Se crearán/reemplazarán estas tablas:
- `clientes_ags`
- `productos`
- `ventas_ags`

Si las tablas ya existen con llaves foraneas, el script ahora inserta con `append` (sin `DROP TABLE`).  
Con `CLEAR_BEFORE_LOAD=true` limpia datos existentes con `DELETE` en orden seguro (`ventas_ags` -> `clientes_ags` -> `productos`).

Tambien se genera `column_mapping_azure_sql.json` con el mapeo de columnas originales a nombres normalizados para SQL Server.
