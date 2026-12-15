# Quickstart

Python 3.13+ required. Install dependencies:

```bash
uv pip install -r requirements.txt
```

For development:

```bash
uv pip install -r requirements-dev.txt
```

## Configuration

1. **settings.json**: Copy `config/settings.sample.json` to `config/settings.json`

| Property | Default | Description |
|----------|---------|-------------|
| `tekla_path` | **required** | Tekla Structures binary directory, e.g. `C:\Program Files\Tekla Structures\2022.0\bin` |
| `context_folder` | `context` | Path to the folder with markdown files. Their contents can be accessed by LLM via `project://context` MCP resource to provide context like project design requirements, element naming conventions, etc. |
| `read_only` | `false` | When `true`, exposes only read-only tools, everything that writes the model is hidden. Selection, view, and query tools remain available |
| `excluded_tags` | `[]` | List of tool tags to hide from the LLM. See [configuration guide](configuration.md#tool-visibility) |
| `embeddings.enabled` | `false` | Enable semantic attribute search |
| `embeddings.embedding_model` | none, **required** when `enabled` | HuggingFace model or local path. The sample uses `teknovizier/minilm-tekla-attr-embed-v1` |

See the [configuration guide](configuration.md#settings-settingsjson) for the full list of settings (embeddings thresholds, tolerances, reports, drawings).

2. **element_types.json**: Copy `config/element_types.sample.json` to `config/element_types.json` and set Tekla classes and numbering prefixes.
3. **semantic_overrides.json**: Copy `config/semantic_overrides.sample.json` to `config/semantic_overrides.json` for attribute name overrides.
4. **base_components.json**: Copy `config/base_components.sample.json` to `config/base_components.json` and configure available components.
5. **report_properties.json**: Copy `config/report_properties.sample.json` to `config/report_properties.json`.

## Running the Server

Configure `mcp_server.py` as a custom server in your MCP client. For client-specific installation instructions see the [MCP Installation Guide](https://mcp-install-instructions.alpic.cloud/servers/tekla-mcp-server).

You will need to update the JSON configuration with your own paths. Replace all `C:\\path\\to\\...` placeholders with the actual locations on your machine:

```json
{
  "mcpServers": {
    "tekla-mcp": {
      "command": "python",
      "args": ["C:\\path\\to\\tekla_mcp_server\\src\\tekla_mcp_server\\mcp_server.py"],
      "env": {
        "TEKLA_MCP_LOG_LEVEL": "INFO",
        "TEKLA_MCP_LOG_FILE_PATH": "C:\\path\\to\\mcp_server.log",
        "TEKLA_MCP_CONFIG_DIR": "C:\\path\\to\\tekla_mcp_server\\config"
      }
    }
  }
}
```

If you run the server from a virtual environment, point `command` to its interpreter and set `PYTHONPATH` to the `src` folder:

```json
{
  "mcpServers": {
    "tekla-mcp": {
      "command": "C:\\path\\to\\tekla_mcp_server\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\tekla_mcp_server\\src\\tekla_mcp_server\\mcp_server.py"],
      "env": {
        "PYTHONPATH": "C:\\path\\to\\tekla_mcp_server\\src",
        "TEKLA_MCP_LOG_LEVEL": "INFO",
        "TEKLA_MCP_LOG_FILE_PATH": "C:\\path\\to\\mcp_server.log",
        "TEKLA_MCP_CONFIG_DIR": "C:\\path\\to\\tekla_mcp_server\\config"
      }
    }
  }
}
```

If this does not work due to Tekla errors (`Trimble.Remoting.RemotingIOException: Cannot connect to remoting service`), run the mcp server in a separate cmd window:

```bash
set PYTHONPATH=src
python src/tekla_mcp_server/mcp_server.py --transport http [--host 127.0.0.1] [--port 9000]
```

OR

```bash
cd src
python -m tekla_mcp_server.mcp_server --transport http [--host 127.0.0.1]  [--port 9000]
```
In MCP configuration json file, put the following as the `mcpServers` section:
```json
  "mcpServers": {
    "tekla-mcp": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "http://localhost:9000/mcp"
      ],
      "env": {
        "TEKLA_MCP_LOG_LEVEL": "INFO",
        "TEKLA_MCP_LOG_FILE_PATH": "C:\\path\\to\\tekla_mcp_server\\mcp_server.log",
        "TEKLA_MCP_CONFIG_DIR": "C:\\path\\to\\tekla_mcp_server\\config"
      }
    }
  }
```

## Troubleshooting

### Python Package Conflict
You may experience a naming conflict with the `clr` package. Solution: rename or delete `C:\Users\User\AppData\Local\Programs\Python\Python313\Lib\site-packages\clr`.

### Tekla Connection Issues
- Ensure Tekla Structures is running and a model is open before using MCP tools
- Check that `tekla_path` in `settings.json` points to the correct Tekla binary directory (e.g. `C:\Program Files\Tekla Structures\2022.0\bin`)
- For Tekla 2026, confirm that `<tekla_path>\Net48Runtime` exists and contains the Tekla libraries
- Ensure the Python process has read access to the Tekla installation directory

### Configuration Not Loading
- Check the log file for errors - all config failures are logged with details
- Ensure all required JSON files exist in the config directory: `settings.json`, `element_types.json`, `semantic_overrides.json`, `base_components.json`, `report_properties.json`
- Validate JSON syntax (trailing commas and comments are not valid JSON)
- Config files are **read once on startup**. Restart the MCP server after any changes

### Embedding Model Issues
- Embeddings are disabled by default. Set `"embeddings": { "enabled": true }` in `settings.json` to resolve fuzzy attribute names semantically
- The embedding model downloads automatically on first use (~120 MB)
- If the download hangs, manually download `teknovizier/minilm-tekla-attr-embed-v1` from HuggingFace and set `embeddings.embedding_model` to the local path
