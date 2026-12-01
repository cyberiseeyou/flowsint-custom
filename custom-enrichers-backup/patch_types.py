import re

with open("src/flowsint_types/__init__.py", "r") as f:
    content = f.read()

# Add imports
if "from .court_case import CourtCase" not in content:
    content = content.replace("from .cidr import CIDR", "from .cidr import CIDR\nfrom .court_case import CourtCase")
if "from .license import License" not in content:
    content = content.replace("from .leak import Leak", "from .leak import Leak\nfrom .license import License")

# Add to __all__
if '"CourtCase"' not in content:
    content = content.replace('"CIDR",', '"CIDR",\n    "CourtCase",')
if '"License"' not in content:
    content = content.replace('"Leak",', '"Leak",\n    "License",')
    
# Add to TYPE_TO_MODEL
if '"courtcase": CourtCase' not in content:
    content = content.replace('"cidr": CIDR,', '"cidr": CIDR,\n    "courtcase": CourtCase,')
if '"license": License' not in content:
    content = content.replace('"leak": Leak,', '"leak": Leak,\n    "license": License,')

with open("src/flowsint_types/__init__.py", "w") as f:
    f.write(content)
