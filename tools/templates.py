"""Project templates: skeleton starters the model then extends."""
import os

_T = {
 "web-app": {"index.html": "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"UTF-8\">\n<title>{name}</title>\n<style>\nbody{font-family:system-ui;margin:2rem}\n</style>\n</head>\n<body>\n<h1>{name}</h1>\n<script>\n</script>\n</body>\n</html>\n",
             "README.md": "# {name}\n\nOpen index.html in a browser.\n"},
 "cli-tool": {"main.py": '""" {name} """\n\ndef main():\n    print("hello from {name}")\n\nif __name__ == "__main__":\n    main()\n',
              "test_main.py": "import unittest\nimport main\n\nclass TestMain(unittest.TestCase):\n    def test_runs(self):\n        main.main()\n\nif __name__ == '__main__':\n    unittest.main()\n"},
 "blood-app": {"main.blood": "// {name} - Blood (pre-alpha). Run blood_guide first, blood_check after edits.\n",
               "README.md": "# {name}\n\nBlood app. Check: `blood check .`\n"},
 "python-lib": {"{name}.py": '""" {name} module. """\n',
                "test_{name}.py": "import unittest\nimport {name}\n\nclass TestLib(unittest.TestCase):\n    def test_import(self):\n        self.assertTrue({name})\n"},
}

@tool(name="list_templates", description="List project templates available for create_from_template.", params={})
def tool_list_templates(args):
    return "Templates: " + ", ".join(sorted(_T))

@tool(name="create_from_template", description="Create a starter project skeleton (web-app, cli-tool, python-lib) in a new folder, then extend it in small steps.",
      params={"template": {"type": "string", "description": "web-app | cli-tool | python-lib | blood-app"},
              "name": {"type": "string", "description": "Project name / folder"}},
      required=["template", "name"])
def tool_create_template(args):
    t = _T.get(str(args["template"]))
    if not t:
        return "Error: unknown template. Available: " + ", ".join(sorted(_T))
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(args["name"]))
    made = []
    for fname, content in t.items():
        path = os.path.join(name, fname.format(name=name))
        if os.path.exists(path):
            return f"Error: {path} already exists; nothing overwritten."
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        open(path, "w", encoding="utf-8").write(content.format(name=name))
        made.append(path)
    return "Created:\n" + "\n".join(made) + "\nNow extend it in small steps."
