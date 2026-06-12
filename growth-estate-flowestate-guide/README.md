# growth-estate-flowestate-guide

Skill autónoma de Hermes para operar FlowEstate en lenguaje natural.

## Que Incluye

- `SKILL.md`: instrucciones de comportamiento para Hermes.
- `scripts/hermes_flowestate.py`: wrapper JSON autónomo para consultar, exportar y mover leads usando la API de FlowEstate.
- `.env.example`: variables necesarias para manejar organizaciones por alias.

## Requisitos

Esta skill no depende del proyecto `asignar-leads`.

Necesita:

- Python 3.10+ disponible para Hermes.
- Acceso HTTP a `https://panel.flowestate.app`.
- Variables de entorno con API keys de FlowEstate.

No requiere dependencias externas de pip. Usa solo libreria estandar de Python.

## Variables De Entorno

Configura estas variables en el entorno de ejecucion de Hermes o en un archivo `.env` ubicado en el directorio desde donde Hermes ejecute el script:

```env
FLOWESTATE_API_KEY_GROWTHESTATE=
FLOWESTATE_API_KEY_FLOWESTATE=
FLOWESTATE_BASE_URL=https://panel.flowestate.app
FLOWESTATE_PAGE_LIMIT=50
ASSIGNMENT_BATCH_SIZE=20
```

Tambien existe fallback temporal:

```env
FLOWESTATE_API_KEY=
```

## Como Subir Al Repo Privado

Copia la carpeta completa:

```text
growth-estate-flowestate-guide/
```

Dentro de tu repo privado:

```text
growth-estate-skills-private/
  growth-estate-flowestate-guide/
    SKILL.md
    README.md
    .env.example
    scripts/
      hermes_flowestate.py
```

## Instalacion En Hermes

```bash
hermes skills tap add github.com/Andresssrr24/growth-estate-skills-private
hermes skills install growth-estate-flowestate-guide
```

## Pruebas Rapidas

Desde la carpeta de la skill o usando la ruta donde Hermes la instale:

```bash
python scripts/hermes_flowestate.py capabilities
python scripts/hermes_flowestate.py --org growthestate members list
python scripts/hermes_flowestate.py --org growthestate stages list
```

## Seguridad

- La skill no usa NeverBounce.
- Las operaciones reales requieren primero plan/dry-run.
- Las operaciones reales requieren confirmacion exacta `CONFIRMAR`.
- No se deben mostrar API keys al usuario.
