<!-- markdownlint-disable-file MD041 -->
普通文本读写（兼容已有 BOM）：

```python
from pathlib import Path

text_path = Path("notes.txt")
text = text_path.read_text(encoding="utf-8-sig")
text_path.write_text(text, encoding="utf-8", newline="\n")
```

JSON 读取：

```python
import json

with open("config.json", "r", encoding="utf-8-sig") as f:
    data = json.load(f)
```

CSV 读取（pandas）：

```python
import pandas as pd

df = pd.read_csv("data.csv", encoding="utf-8-sig")
```

### Node.js 约定

```js
const fs = require("fs");

const text = fs.readFileSync(path, "utf8");
fs.writeFileSync(path, text, "utf8");
```
