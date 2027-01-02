A Blender add-on for designing parts in Python with [build123d](https://build123d.readthedocs.io/en/latest/). Write a script in any editor, and its parts appear in Blender and update each time you save.

- <b>Model with plain build123d.</b> Scripts don't need any Blender code, and they run in the background while you carry on working.
- <b>Adjust sizes in Blender.</b> The panel finds the parameters in your script and lets you change them there.
- <b>Keep your Blender work.</b> Parts are updated in place, so the modifiers and materials you add are kept.
- <b>Work on several parts together.</b> One .blend file can hold many scripts, alongside anything else you have modelled or imported.
- <b>Render and animate.</b> Use Blender's own tools for images, or move and reshape parts on its timeline from a script.

build123d is included, so there's nothing else to install.

<p align="center"><img width="90%" alt="A motorbike in Blender's 3D viewport with three of its parts highlighted, beside the build123d panel listing three scripts and the parameters of the selected one" src="images/several-scripts.png" /></p>

<p align="center"><i>Three scripts in one .blend file, each shown in its own colour, making parts to fit an imported model.</i></p>

## Install:

- Download [build123d_blender-0.0.5.zip](https://github.com/timhutton/build123d_blender/releases/download/0.0.5/build123d_blender-0.0.5.zip)
- Install it in Blender: <b>Edit > Preferences > Add-ons > Install from Disk...</b>

<p align="center"><img width="50%" src="https://github.com/user-attachments/assets/52fdf7bd-826e-4f51-b80f-97332efc3451" /></p>

- This release doesn't have the panel, parameters or helpers described below yet. To get those, build the add-on zip from this repository with `blender --background --python build.py`.
- (If there are version conflicts then use `build.py` to build the add-on zip for your version of Blender. Also [let me know](https://github.com/timhutton/build123d_blender/issues).)

## Using the panel:

In the 3D viewport press N to open the sidebar, choose the <b>build123d</b> tab, press <b>Add Script</b> and pick a script. After that the script runs again whenever you save it, from any editor. Errors are shown in the panel.

Scripts run in background processes, so you can keep using Blender while they do. Saving again or pressing the X stops the current run. (Scripts that import `bpy` or `build123d_blender` have to run inside Blender, so it freezes until they finish.)

The script can be plain build123d, with no Blender code:

```python
from build123d import *

width = 40
plate = Box(width, 30, 5) - Cylinder(4, 5)
```

Parts in global variables are shown, named after the variable. If any parts have a `label` then only those are shown. Variables starting with an underscore are ignored. If the script calls `add_part_to_scene()` itself then only those parts are shown.

### Using several scripts:

Press + to add more scripts to the scene. Each has its own parts and parameters, and only the scripts that change are run again. Several scripts can run at once, and each one's parts appear when it finishes.

- To change how many run at once, set the <b>Parallel script limit</b> in the add-on's preferences (<b>Edit > Preferences > Add-ons</b>). More can be faster, but each one needs its own copy of build123d in memory (about 650 MB). Use 1 to run the scripts in the order of the list, for example if one reads a file that another writes.
- Scripts that have to run inside Blender wait for the scripts that started before them, so they can use those scripts' parts.
- Select a script in the list to see its parameters, or select one of its parts in the 3D viewport. The arrow button beside the list does the reverse: it selects all of the script's parts. Double-click it to rename it.
- After opening a .blend file, press <b>Run</b> or <b>Run All</b> to start watching the scripts for changes. (Opening a file never runs a script by itself.)
- If two scripts have a part with the same name then one of the objects is called e.g. `lid (tray)`.
- The same script can be added more than once, to show it with different parameters.
- Pressing − removes a script from the list and deletes its parts from the scene. The script's file isn't deleted.

<p align="center"><img width="90%" alt="The handlebar grips outlined in the 3D viewport, with their script selected in the panel" src="images/select-parts.png" /></p>

<p align="center"><i>The arrow button has selected everything that the <code>handlebar_grips</code> script made.</i></p>

### Adjusting parameters:

The panel lists the numbers, on/off values and text that the script gives to its global variables, such as `width = 40` above. Change one and the script runs again with the new value.

- Adjusted values are saved in the .blend file, and the arrow beside each one goes back to the script's value. The script's file isn't changed unless you press <b>Save to Script</b>, which writes the adjusted values into it. (If the script is open in an editor, reload it there afterwards.)
- If you edit an adjusted value in the script then the script's new value is used. Other adjustments are kept.
- Headings like `# ---- Lid ----` split the list into sections. A comment on the same line as a value is shown when you hover over the icon beside it.
- Values calculated from others (`depth = width / 2`) aren't listed, but follow the values they use. Variables that are set more than once, or that start with an underscore, aren't listed either.

## Helpers for your scripts:

The add-on includes `bd_helpers`, a small optional library for build123d scripts: rounding that falls back to a smaller radius, joins and cuts that check their result, turned shapes with repeated patterns, and checks on the finished part. It can also check whether a part will 3D print without support, measure the gaps and movement between parts, and roughly compare vents with the cooling needed. It doesn't use Blender, so the same scripts run outside it too, and scripts that import it still run in the background. See [bd_helpers](https://github.com/kaloth/bd_helpers).

## Controlling Blender from a script:

The panel is all you need for most designs. For more control, such as for animation, a script can add its parts to the scene itself by calling `add_part_to_scene()`:

```python
from bl_ext.user_default.build123d_blender import *
import bpy
from build123d import *

# make a build123d part
box = Box(2, 2, 2) - Sphere(1.2)
box.label = "box"  # (Parts with labels will update their named Blender objects each time.)
box.color = (1, 0.5, 0)

# add it to the Blender scene
add_part_to_scene(box)
```

Then iterate on your design. Running the script again updates the object in place, so modifiers and materials that you have added in Blender are kept. (To start afresh, or to remove parts that are no longer in your script, call `delete_all_generated_objects()` first.)

<img width="70%" alt="A screenshot of using build123d in Blender" src="https://github.com/user-attachments/assets/c82fdecf-cc76-481f-bbaa-932b8a3c829d" />

### Animating movement:

Animations use Blender's own timeline, so you can play them in the viewport and render them as usual. To animate objects moving, call `move_part_in_scene()`:

```python
from bl_ext.user_default.build123d_blender import *
import bpy
from build123d import *
from py_gearworks import *

num_gear_teeth = 12
num_rack_teeth = 8
module = 0.2
height = 0.5
rack_pitch = module * PI
gear_data = SpurGear(number_of_teeth=num_gear_teeth, module=module, height=height, profile_shift=0.25)
rack_data = InvoluteRack(number_of_teeth=num_rack_teeth, module=module, height=height)

rack_data.mesh_to(gear_data, target_dir=LEFT, offset=2, backlash=0.01)

gear = gear_data.build_part()
gear.label = "gear"
gear.color = (1, 0.8, 0)

rack = rack_data.build_part()
rack.label = "rack"
rack.color = (0.2, 1, 0.5)

delete_all_generated_objects()
add_part_to_scene(gear)
add_part_to_scene(rack)
num_frames = 100
for frame in range(num_frames):
    rack_movement = -0.03 * frame
    gear_rotation_degrees = (360 / num_gear_teeth) * (rack_movement / rack_pitch)
    rack.position = (0, rack_movement, 0)
    gear.orientation = (0, 0, -gear_rotation_degrees)
    assert gear.distance(rack) > 0, f"Gear and rack have no clearance in frame {frame}"
    move_part_in_scene(gear, frame=frame)
    move_part_in_scene(rack, frame=frame)
set_frame_range(0, num_frames-1)

```

https://github.com/user-attachments/assets/5f8e2dd7-9be4-4002-acab-8c1edd01fc16

### Animating shape parameters:

By calling `add_part_to_scene()` with a `frame` parameter, the shape of an object can be animated:

```python
from bl_ext.user_default.build123d_blender import *
import bpy
from build123d import *
from py_gearworks import *

def get_part(radius):
    part = Box(2 + radius, 2 + radius * 1.5, 2) - Sphere(1.2 + radius)
    part.label = "box"
    part.color = (1, 0, 0)
    return part

delete_all_generated_objects()
start_radius = 1.2
end_radius = 2
num_frames = 30
for frame in range(num_frames):
    radius = frame * (end_radius - start_radius) / (num_frames - 1)
    box = get_part(radius)
    add_part_to_scene(box, frame=frame)
set_frame_range(0, num_frames-1)
```

https://github.com/user-attachments/assets/e619bf36-4aa8-481c-8ae7-a66d9046ebaa

## Examples:

See the [examples/](examples) folder. `example5_panel.py` is for the panel, and the others control Blender themselves.

## API:

| function | description |
| ---- | ---- |
| `add_part_to_scene(part)` | Converts a build123d part to a Blender object and adds it to the scene. If there is already a generated object with the same label then it is updated, keeping its modifiers and materials. |
| `add_part_to_scene(part, frame)` | Converts a build123d part to a Blender object and adds it to the scene, keyframing its visibility so that it only appears in a single frame. |
| `move_part_in_scene(part, frame)` | Sets a keyframe on the transform for an existing part. |
| `delete_all_generated_objects()` | Deletes all Blender objects that were generated by build123d_blender. |
| `set_frame_range(start_frame, end_frame)` | Set Blender's timeline range. |

## Why Blender?

build123d has other viewers, such as [OCP CAD Viewer](https://marketplace.visualstudio.com/items?itemName=bernhard-42.ocp-cad-viewer) for Visual Studio Code. Showing parts in Blender means that:
- You can design a part in place, next to meshes, scans and other models that it has to fit.
- You can mix precise CAD parts with Blender's own modelling, modifiers and materials.
- High-quality renders need no exporting.

It also avoids some limits of other ways to animate build123d, such as [bd_animation](https://github.com/bernhard-42/bd_animation):
- You move the parts directly in your own loops and functions, instead of collecting all the transforms into flat arrays.
- Shape parameters can be animated, not only the positions of the finished parts.
- The build123d objects really move, so a script can check for collisions while a mechanism runs.
- You don't need an assembly that knows about every part.

[blendquery](https://github.com/uki-dev/blendquery) is a similar add-on, but it has been archived.

## Credits:

The motorbike in the screenshots is the Mirandetta by [Ivan Miranda](https://ivanmiranda.com), with some parts redesigned using build123d. Its files aren't included here.
