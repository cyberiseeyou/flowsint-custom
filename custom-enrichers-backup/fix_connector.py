import re

with open('flowsint-enrichers/src/flowsint_enrichers/n8n/connector.py', 'r') as f:
    content = f.read()

fixed = content.replace(
    'from flowsint_types.registry import get_type',
    'from flowsint_types.registry import get_type, load_all_types\n        load_all_types()'
)

with open('flowsint-enrichers/src/flowsint_enrichers/n8n/connector.py', 'w') as f:
    f.write(fixed)
