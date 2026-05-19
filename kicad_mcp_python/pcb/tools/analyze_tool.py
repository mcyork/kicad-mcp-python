from dotenv import load_dotenv

from kipy.proto.board.board_types_pb2 import (
    BoardLayer,
    PadType,
    ViaType,
    ZoneType,
)

from ...utils.convert_proto import (
    BOARDITEM_TYPE_CONFIGS,
    get_object_type,
)

from ..pcbmodule import PCBTool
from ...core.mcp_manager import ToolManager

from ...utils.kicad_cli import KiCadPCBConverter

from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent

load_dotenv()


def _vec(v):
    """Vector2 → {x_nm, y_nm} dict. Returns None on missing attr."""
    if v is None:
        return None
    try:
        return {"x_nm": v.x, "y_nm": v.y}
    except AttributeError:
        return None


def _layer(value):
    """BoardLayer enum value → name string."""
    try:
        return BoardLayer.Name(value)
    except (TypeError, ValueError):
        return str(value)


class BoardAnalyzer(ToolManager, PCBTool):
    """
    A class that gathers tools for analyzing the board and retrieving information, used in manipulate_tool.
    """

    def __init__(self, mcp: FastMCP):
        super().__init__(mcp)
        self.pcb_converter = KiCadPCBConverter()
        self.add_tool(self.get_board_status)
        self.add_tool(self.get_items_by_type)
        self.add_tool(self.get_item_type_args_hint)

    # ------------------------------------------------------------------
    # Per-type serializers — explicit dict shapes (mcyork fork)
    # ------------------------------------------------------------------

    def _serialize_footprint(self, fp):
        return {
            "id": fp.id.value,
            "reference": fp.reference_field.text.value,
            "value": fp.value_field.text.value,
            "footprint": str(fp.definition.id),  # "library:entry"
            "library": fp.definition.id.library,
            "footprint_name": fp.definition.id.name,
            "position": _vec(fp.position),
            "orientation_deg": fp.orientation.degrees,
            "layer": _layer(fp.layer),
            "locked": fp.locked,
            "pad_count": len(fp.definition.pads),
        }

    def _serialize_pad(self, pad):
        return {
            "id": pad.id.value,
            "number": pad.number,
            "position": _vec(pad.position),
            "net": pad.net.name,
            "type": PadType.Name(pad.pad_type),
        }

    def _serialize_track(self, tr):
        return {
            "id": tr.id.value,
            "start": _vec(tr.start),
            "end": _vec(tr.end),
            "layer": _layer(tr.layer),
            "net": tr.net.name,
            "width_nm": tr.width,
            "length_nm": tr.length(),
            "locked": tr.locked,
        }

    def _serialize_arc(self, a):
        return {
            "id": a.id.value,
            "start": _vec(a.start),
            "mid": _vec(a.mid),
            "end": _vec(a.end),
            "layer": _layer(a.layer),
            "net": a.net.name,
        }

    def _serialize_via(self, v):
        out = {
            "id": v.id.value,
            "position": _vec(v.position),
            "net": v.net.name,
            "type": ViaType.Name(v.type),
            "locked": v.locked,
        }
        try:
            out["diameter_nm"] = v.diameter
        except (ValueError, IndexError):
            out["diameter_nm"] = None
        return out

    def _serialize_zone(self, z):
        is_rule_area = z.is_rule_area()
        return {
            "id": z.id.value,
            "type": ZoneType.Name(z.type),
            "name": z.name,
            "net": None if is_rule_area else z.net.name,
            "layers": [_layer(l) for l in z.layers],
            "priority": z.priority,
            "filled": z.filled,
            "locked": z.locked,
        }

    def _serialize_board_text(self, t):
        return {
            "id": t.id.value,
            "value": t.value,
            "position": _vec(t.position),
            "layer": _layer(t.layer),
            "locked": t.locked,
        }

    def _serialize_item(self, item, item_type):
        """Dispatch to a per-type serializer. Falls back to str() for types not yet covered."""
        try:
            if item_type == "FootprintInstance":
                return self._serialize_footprint(item)
            if item_type == "Pad":
                return self._serialize_pad(item)
            if item_type == "Track":
                return self._serialize_track(item)
            if item_type == "Arc":
                return self._serialize_arc(item)
            if item_type == "Via":
                return self._serialize_via(item)
            if item_type == "Zone":
                return self._serialize_zone(item)
            if item_type == "BoardText":
                return self._serialize_board_text(item)
            # BoardGraphicShape / BoardTextBox / Dimension / Field / Footprint3DModel / Net
            # not yet covered — fall back to kipy's repr for now.
            return str(item)
        except Exception as e:
            return {"serialize_error": f"{type(e).__name__}: {e}"}

    # ------------------------------------------------------------------
    # MCP tools
    # ------------------------------------------------------------------

    def get_board_status(self):
        """
        Retrieves the comprehensive status of the current PCB board including all components and visual representation.

        This method collects information about all board items (footprints, tracks, vias, pads, etc.)
        and generates a visual representation of the current board state.

        Returns:
            list: A two-element list containing:
                - dict: Dictionary with board item types as keys and lists of serialized item dicts as values.
                    Failed item types will have error message strings instead of item lists.
                - ImageContent: JPEG image representation of the current board layout
                            generated via SVG conversion.
        """
        result = {}
        for item_type in BOARDITEM_TYPE_CONFIGS.keys():
            try:
                items = self.board.get_items(get_object_type(item_type))
                result[item_type] = [self._serialize_item(item, item_type) for item in items]
            except Exception as e:
                result[item_type] = f"Not yet implemented, {str(e)}"

        base64_image = self.pcb_converter.pcb_to_jpg_via_svg(
            boardname=self.board.name,
        )

        return [
            result,
            ImageContent(
                type="image",
                data=base64_image,
                mimeType="image/jpeg",
            ),
        ]

    def get_items_by_type(self, item_type: str):
        """
        Retrieves the list of items of the specified type from the board.
        The item_type should be one of the keys in BOARDITEM_TYPE_CONFIGS.

        Args:
            item_type (str): The item type (e.g., 'FootprintInstance', 'Via', 'Track')

        Returns:
            dict: A dictionary mapping each item's id to its serialized form.
        """
        items = self.board.get_items(get_object_type(item_type))
        return {item.id.value: self._serialize_item(item, item_type) for item in items}

    def get_item_type_args_hint(self, item_type: str):
        """
        Retrieves the configuration arguments for a specific board item type.

        Args:
            item_type (str): The item type (e.g., 'FootprintInstance', 'Via', 'Track')

        Returns:
            dict: A dictionary containing the configuration arguments for the specified item type.
        """
        result = BOARDITEM_TYPE_CONFIGS[item_type]
        return result


class AnalyzeTools:

    @classmethod
    def register_tools(self, mcp: FastMCP):
        """
        Registers the manipulation tools with the given MCP instance.

        Args:
            mcp (FastMCP): The MCP instance to register the tools with.
        """
        # Register board analyzer
        BoardAnalyzer(mcp)
