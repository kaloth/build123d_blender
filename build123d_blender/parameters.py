""" Copyright 2026 Tim Hutton

    This file is part of build123d_blender.

    build123d_blender is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    build123d_blender is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with build123d_blender. If not, see <http://www.gnu.org/licenses/>."""

"""The list of a script's parameters in the panel, and the controls that adjust them.

Adjusted values are kept in the .blend file. The script itself only changes if the user
presses Save to Script.
"""

import ast
import itertools
import math

import bpy

from .runner import find_parameters


def get_value(self):
    return ast.literal_eval(self.value)


def set_value(self, value):
    self.value = repr(value)


def number_property(decimals, step):
    def set_number(self, value):
        old = get_value(self)
        if math.isclose(value, old, rel_tol=1e-6):
            return  # (Blender's numbers are less precise than Python's)
        value = round(value, decimals)  # (so that the value used is the one shown)
        if value.is_integer() and isinstance(ast.literal_eval(self.default), int):
            value = int(value)
        set_value(self, value)

    return bpy.props.FloatProperty(
        name="Value", description="Adjust this value and run the script again. The script's file isn't changed",
        precision=decimals, step=round(step * 100), get=get_value, set=set_number)


class Build123dParameter(bpy.types.PropertyGroup):
    # (name is already a property of every PropertyGroup)
    kind: bpy.props.StringProperty()
    default: bpy.props.StringProperty()  # the value in the script, as Python code
    value: bpy.props.StringProperty()  # the value to use, as Python code
    section: bpy.props.StringProperty()
    comment: bpy.props.StringProperty()

    # The controls. All of them show and change self.value.
    count: bpy.props.IntProperty(
        name="Value", description="Adjust this value and run the script again. The script's file isn't changed",
        get=get_value, set=set_value)
    switch: bpy.props.BoolProperty(
        name="Value", description="Change this value and run the script again. The script's file isn't changed",
        get=get_value, set=set_value)
    text: bpy.props.StringProperty(
        name="Value", description="Change this value and run the script again. The script's file isn't changed",
        get=get_value, set=set_value)

    @property
    def is_adjusted(self):
        return self.value != self.default

    @property
    def control(self):
        """The name of the property to show."""
        if self.kind != "NUMBER":
            return self.kind.lower()
        default = ast.literal_eval(self.default)
        decimals = next((n for n in range(2, 6) if round(default, n) == default), 6)
        return f"number_{decimals}_{'small' if abs(default) < 10 else 'large'}"


# Blender can't change a control's precision and step while running, so there is one of each.
for _decimals in range(2, 7):
    for _size, _step in (("small", 0.1), ("large", 1)):
        Build123dParameter.__annotations__[f"number_{_decimals}_{_size}"] = number_property(_decimals, _step)


saved_fields = ("name", "kind", "default", "value", "section", "comment")


def get_adjusted(script):
    """Return the adjusted parameters in the form that execute_script() needs."""
    return {p.name: (p.default, p.value) for p in script.parameters if p.is_adjusted}


def update_list(script):
    """List the parameters of a script in the panel, keeping any adjustments.

    If a value has been edited in the file since it was adjusted then the file's value is used.
    Returns the names of the parameters that this happened to.
    """
    try:
        with open(script.path, "rb") as f:
            found = find_parameters(f.read())
    except (OSError, SyntaxError, ValueError):
        if script.listed_script == script.script:
            return []  # keep the old list until the file has been fixed
        found = []
    adjusted = get_adjusted(script)
    if bpy.path.basename(script.listed_script) != bpy.path.basename(script.script):
        adjusted = {}  # it is a different script (otherwise the file may just have been moved)
    script.listed_script = script.script
    script.parameters.clear()
    dropped = []
    for parameter in found:
        item = script.parameters.add()
        default, value = adjusted.pop(parameter.name, (parameter.default, parameter.default))
        if default != parameter.default:
            if value != parameter.default:  # (not if the file now has the adjusted value)
                dropped.append(parameter.name)
            value = parameter.default
        item.value = value
        for field in saved_fields:
            if field != "value":
                setattr(item, field, getattr(parameter, field))
    return dropped + list(adjusted)


class BUILD123D_OT_reset_parameter(bpy.types.Operator):
    bl_idname = "build123d.reset_parameter"
    bl_label = "Reset"
    bl_options = {"INTERNAL", "UNDO"}

    name: bpy.props.StringProperty()  # empty for all of them

    @classmethod
    def description(cls, context, properties):
        if not properties.name:
            return "Go back to the values in the script"
        script = context.scene.build123d_blender.active_script
        item = script and script.parameters.get(properties.name)
        if not item:
            return ""
        action = "Go back to the value in the script" if item.is_adjusted else "Value in the script"
        return f"{item.comment}\n{action}: {item.default}".strip()

    def execute(self, context):
        script = context.scene.build123d_blender.active_script
        for item in script.parameters if script else []:
            if self.name in ("", item.name):
                item.value = item.default
        return {"FINISHED"}


def draw(layout, script, notice):
    """Draw the controls, grouped under the headings in the script."""
    if not script.script or script.listed_script != script.script or not script.parameters:
        return
    layout.separator()
    layout.label(text="Parameters")
    if any(item.is_adjusted for item in script.parameters):
        row = layout.row(align=True)
        row.operator("build123d.save_parameters", icon="FILE_TICK")
        row.operator("build123d.reset_parameter", text="Reset All", icon="LOOP_BACK").name = ""
    if notice:
        layout.label(text=notice, icon="INFO")
    groups = itertools.groupby(script.parameters, lambda item: item.section)
    for i, (section, items) in enumerate(groups):
        items = list(items)
        body = layout
        if section:
            header, body = layout.panel(f"BUILD123D_PT_section_{section}", default_closed=i > 0)
            # (the icon shows which closed sections have adjusted values in them)
            header.label(text=section, icon="GREASEPENCIL" if any(item.is_adjusted for item in items) else "NONE")
        if not body:
            continue
        column = body.column(align=True)
        for item in items:
            row = column.row(align=True)
            row.prop(item, item.control, text=item.name)
            row.operator("build123d.reset_parameter", text="", emboss=False,
                         icon="LOOP_BACK" if item.is_adjusted else "INFO" if item.comment else "BLANK1"
                         ).name = item.name


classes = (Build123dParameter, BUILD123D_OT_reset_parameter)
