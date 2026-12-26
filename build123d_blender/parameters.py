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
import json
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


def get_adjusted(settings):
    """Return the adjusted parameters in the form that execute_script() needs."""
    return {p.name: (p.default, p.value) for p in settings.parameters if p.is_adjusted}


def update_list(settings):
    """List the parameters of the chosen script, keeping any adjustments.

    If a value has been edited in the script since it was adjusted then the script's value is used.
    Returns the names of the parameters that this happened to.
    """
    path = settings.path
    try:
        with open(path, "rb") as f:
            found = find_parameters(f.read())
    except (OSError, SyntaxError, ValueError):
        found = None
    if settings.listed_script == settings.script:
        if found is None:
            return []  # keep the old list until the script has been fixed
        adjusted = get_adjusted(settings)
    else:  # a different script was chosen
        others = json.loads(settings.other_scripts or "{}")
        others[settings.listed_script] = get_adjusted(settings)
        adjusted = others.pop(settings.script, {})
        settings.other_scripts = json.dumps({script: values for script, values in others.items() if values})
        settings.listed_script = settings.script
    settings.parameters.clear()
    dropped = []
    for parameter in found or []:
        item = settings.parameters.add()
        for field in ("name", "kind", "default", "section", "comment"):
            setattr(item, field, getattr(parameter, field))
        item.value = item.default
        default, value = adjusted.pop(item.name, (item.default, item.default))
        if default == item.default:
            item.value = value
        elif value != item.default:  # (not if the script now has the adjusted value)
            dropped.append(item.name)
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
        item = context.scene.build123d_blender.parameters.get(properties.name)
        if not item:
            return ""
        action = "Go back to the value in the script" if item.is_adjusted else "Value in the script"
        return f"{item.comment}\n{action}: {item.default}".strip()

    def execute(self, context):
        for item in context.scene.build123d_blender.parameters:
            if self.name in ("", item.name):
                item.value = item.default
        return {"FINISHED"}


def draw(layout, settings, notice):
    """Draw the controls, grouped under the headings in the script."""
    if not settings.script or settings.listed_script != settings.script or not settings.parameters:
        return
    layout.separator()
    layout.label(text="Parameters")
    if any(item.is_adjusted for item in settings.parameters):
        row = layout.row(align=True)
        row.operator("build123d.save_parameters", icon="FILE_TICK")
        row.operator("build123d.reset_parameter", text="Reset All", icon="LOOP_BACK").name = ""
    if notice:
        layout.label(text=notice, icon="INFO")
    groups = itertools.groupby(settings.parameters, lambda item: item.section)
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
