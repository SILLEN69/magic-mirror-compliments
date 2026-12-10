import json
from assistant_runtime import Runtime
print(json.dumps(Runtime().admin_status(), ensure_ascii=False))
