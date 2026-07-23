"""Quick smoke test for ui-tars official parser."""
import sys
sys.path.insert(0, r"D:\programming\fagougou\GUI-agent\src")

from ui_tars.action_parser import parse_xml_action_65_with_validate_soft

content = ('<seed:tool_call>'
           '<function name="click">'
           '<parameter name="point" string="true">'
           '<point>500 300</point>'
           '</parameter>'
           '</function>'
           '</seed:tool_call>')

schemas = [{
    "name": "click",
    "description": "click",
    "parameters": {
        "type": "object",
        "properties": {"point": {"type": "string"}},
        "required": ["point"]
    }
}]

actions = parse_xml_action_65_with_validate_soft(content, schemas)
print("Parsed:", actions)

# Test with the full schema set from vision_tool
from manual_agent.vision_tool import PURE_GUI_SCHEMAS, _parse_actions
actions2 = _parse_actions(content)
print("Full schemas parsed:", actions2)
print("OK!")
