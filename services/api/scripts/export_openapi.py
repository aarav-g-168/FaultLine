import json
from pathlib import Path

from faultline.config import Settings
from faultline.main import create_app

root = Path(__file__).resolve().parents[3]
app = create_app(Settings(_env_file=None, jwt_secret='schema-generation-only-' + 'x' * 32))
target = root / 'packages/api-client/openapi.json'
target.write_text(json.dumps(app.openapi(), indent=2) + '\n', encoding='utf-8')
app.state.engine.dispose()
print(target)
