// What the race marks look like, for the 3D race view (race_scene3d.js) and the 3D replay
// films (scripts/replay3d/mark_shapes.py). Everything after "export default" is plain JSON.
//
// "rules" and "tops" pick a shape from the mark's own words on Marks & lines: the first whose
// pattern is found in that field (lower case; "all" is buoy and top mark together) wins.
// A shape is parts, measured up from the water and brought to the real size by "scale" (the
// club's barrel stands 1.5 m to the very top; its outfall, fairway and cardinal buoys 2 m): "turn" is a profile of [radius, height] spun
// round the mast, a slice of it with "from" and "sweep" in degrees; "bar" is a rod between
// two [x, up, z] points, or a disc when it is short and fat. A top mark stands at "head".
export default {
  "paint": {"yellow": "#ffd21a", "orange": "#ff7a1a", "red": "#e0202e", "green": "#12a150", "black": "#1b1d22", "white": "#f4f6f8", "grey": "#8d959d", "hull": "#4a2430", "rust": "#7a3524"},
  "rules": [
    ["top", "component of", null],
    ["all", "\\bnorth\\w*\\s+cardinal", "north"],
    ["all", "\\bsouth\\w*\\s+cardinal", "south"],
    ["all", "\\beast\\w*\\s+cardinal", "east"],
    ["all", "\\bwest\\w*\\s+cardinal", "west"],
    ["all", "safe.?water|fairway|red\\W+(and\\W+)?white|white\\W+(and\\W+)?red", "fairway"],
    ["name", "outfall|welsh water", "outfall"],
    ["buoy", "\\bcone|conical", "cone"],
    ["buoy", "barrel|^\\s*$", "barrel"],
    ["all", "", "can"]
  ],
  "tops": [
    ["all", "^\\s*$", "ball"],
    ["top", "spher|ball", "ball"],
    ["top", "\\bx\\b|cross", "x"]
  ],
  "shapes": {
    "barrel": {"scale": 0.322, "head": 3.24, "parts": [
      {"turn": [[1.13, -0.4], [1.15, 0.42]], "paint": "hull"},
      {"turn": [[1.16, 0.42], [1.18, 0.5], [1.18, 0.74], [1.08, 0.84], [0, 0.86]], "paint": "body"},
      {"turn": [[0.17, 0.84], [0.12, 1.1]], "paint": "black"},
      {"turn": [[0, 1.02], [0.6, 1.02], [0.66, 1.1], [0.66, 1.5], [0.7, 1.62], [0.7, 2.7], [0.66, 2.82], [0.66, 3.16], [0.6, 3.24], [0, 3.24]], "paint": "body"}
    ]},
    "can": {"scale": 0.403, "head": 2.6, "parts": [
      {"turn": [[0.95, -0.4], [0.95, 2.55], [0.9, 2.6], [0, 2.6]], "paint": "body"}
    ]},
    "cone": {"scale": 0.5, "head": 2.95, "parts": [
      {"turn": [[1.05, -0.4], [1.05, 0.5], [0.08, 3.0], [0, 3.0]], "paint": "body"}
    ]},
    "outfall": {"scale": 0.476, "parts": [
      {"turn": [[1.0, -0.3], [1.0, 0.12]], "paint": "hull"},
      {"turn": [[1.02, 0.12], [1.02, 0.46], [0.94, 0.52], [0, 0.52]], "paint": "yellow"},
      {"turn": [[0.44, 0.5], [0.4, 2.72], [0.3, 2.8], [0, 2.8]], "paint": "yellow"},
      {"bar": [[0, 1.65, -0.07], [0, 1.65, 0.07]], "r": 0.98, "paint": "yellow"},
      {"bar": [[-0.07, 1.65, 0], [0.07, 1.65, 0]], "r": 0.98, "paint": "yellow"},
      {"bar": [[-0.2, 2.75, 0], [-0.12, 3.55, 0]], "r": 0.035, "paint": "yellow"},
      {"bar": [[0.2, 2.75, 0], [0.12, 3.55, 0]], "r": 0.035, "paint": "yellow"},
      {"bar": [[0, 2.75, -0.2], [0, 3.55, -0.12]], "r": 0.035, "paint": "yellow"},
      {"bar": [[0, 2.75, 0.2], [0, 3.55, 0.12]], "r": 0.035, "paint": "yellow"},
      {"bar": [[-0.3, 3.55, 0], [0.3, 4.15, 0]], "r": 0.075, "paint": "yellow"},
      {"bar": [[0.3, 3.55, 0], [-0.3, 4.15, 0]], "r": 0.075, "paint": "yellow"},
      {"bar": [[0, 3.55, -0.3], [0, 4.15, 0.3]], "r": 0.075, "paint": "yellow"},
      {"bar": [[0, 3.55, 0.3], [0, 4.15, -0.3]], "r": 0.075, "paint": "yellow"}
    ]},
    "fairway": {"scale": 0.476, "parts": [
      {"turn": [[1.0, -0.3], [1.05, 0.3]], "paint": "rust"},
      {"turn": [[1.07, 0.3], [1.07, 0.72], [0.98, 0.86], [0.44, 1.0]], "from": 0, "sweep": 90, "paint": "red"},
      {"turn": [[1.07, 0.3], [1.07, 0.72], [0.98, 0.86], [0.44, 1.0]], "from": 90, "sweep": 90, "paint": "white"},
      {"turn": [[1.07, 0.3], [1.07, 0.72], [0.98, 0.86], [0.44, 1.0]], "from": 180, "sweep": 90, "paint": "red"},
      {"turn": [[1.07, 0.3], [1.07, 0.72], [0.98, 0.86], [0.44, 1.0]], "from": 270, "sweep": 90, "paint": "white"},
      {"turn": [[0.43, 0.95], [0.4, 2.24], [0.36, 2.28], [0, 2.28]], "from": 0, "sweep": 90, "paint": "red"},
      {"turn": [[0.43, 0.95], [0.4, 2.24], [0.36, 2.28], [0, 2.28]], "from": 90, "sweep": 90, "paint": "white"},
      {"turn": [[0.43, 0.95], [0.4, 2.24], [0.36, 2.28], [0, 2.28]], "from": 180, "sweep": 90, "paint": "red"},
      {"turn": [[0.43, 0.95], [0.4, 2.24], [0.36, 2.28], [0, 2.28]], "from": 270, "sweep": 90, "paint": "white"},
      {"turn": [[0.1, 2.28], [0.1, 2.45]], "paint": "red"},
      {"turn": [[0, 2.44], [0.36, 2.44], [0.36, 2.5], [0, 2.5]], "paint": "red"},
      {"bar": [[0.24, 2.5, 0.0], [0.15, 3.46, 0.0]], "r": 0.035, "paint": "red"},
      {"bar": [[-0.24, 2.5, 0.0], [-0.15, 3.46, 0.0]], "r": 0.035, "paint": "red"},
      {"bar": [[0.0, 2.5, 0.24], [0.0, 3.46, 0.15]], "r": 0.035, "paint": "red"},
      {"bar": [[0.0, 2.5, -0.24], [0.0, 3.46, -0.15]], "r": 0.035, "paint": "red"},
      {"bar": [[0.22, 3.02, -0.02], [0.22, 3.02, 0.02]], "r": 0.36, "paint": "red"},
      {"bar": [[-0.22, 3.02, 0.02], [-0.22, 3.02, -0.02]], "r": 0.36, "paint": "red"},
      {"bar": [[-0.02, 3.02, 0.22], [0.02, 3.02, 0.22]], "r": 0.36, "paint": "red"},
      {"bar": [[0.02, 3.02, -0.22], [-0.02, 3.02, -0.22]], "r": 0.36, "paint": "red"},
      {"turn": [[0, 3.44], [0.19, 3.44], [0.19, 3.5], [0, 3.5]], "paint": "red"},
      {"turn": [[0.12, 3.5], [0.12, 4.1]], "paint": "grey"},
      {"turn": [[0.13, 4.1], [0.11, 4.2], [0, 4.2]], "paint": "white"}
    ]},
    "north": {"scale": 0.408, "parts": [
      {"turn": [[1.13, -0.4], [1.15, 0.42]], "paint": "hull"},
      {"turn": [[1.16, 0.42], [1.18, 0.5], [1.18, 0.74], [1.08, 0.84], [0, 0.86]], "paint": "yellow"},
      {"turn": [[0.42, 0.86], [0.42, 2.11]], "paint": "yellow"},
      {"turn": [[0.42, 2.11], [0.42, 3.36], [0, 3.36]], "paint": "black"},
      {"turn": [[0.05, 3.36], [0.05, 4.6]], "paint": "black"},
      {"turn": [[0, 3.73], [0.38, 3.73], [0, 4.28]], "paint": "black"},
      {"turn": [[0, 4.35], [0.38, 4.35], [0, 4.9]], "paint": "black"}
    ]},
    "south": {"scale": 0.408, "parts": [
      {"turn": [[1.13, -0.4], [1.15, 0.42]], "paint": "hull"},
      {"turn": [[1.16, 0.42], [1.18, 0.5], [1.18, 0.74], [1.08, 0.84], [0, 0.86]], "paint": "black"},
      {"turn": [[0.42, 0.86], [0.42, 2.11]], "paint": "black"},
      {"turn": [[0.42, 2.11], [0.42, 3.36], [0, 3.36]], "paint": "yellow"},
      {"turn": [[0.05, 3.36], [0.05, 4.6]], "paint": "black"},
      {"turn": [[0, 3.73], [0.38, 4.28], [0, 4.28]], "paint": "black"},
      {"turn": [[0, 4.35], [0.38, 4.9], [0, 4.9]], "paint": "black"}
    ]},
    "east": {"scale": 0.408, "parts": [
      {"turn": [[1.13, -0.4], [1.15, 0.42]], "paint": "hull"},
      {"turn": [[1.16, 0.42], [1.18, 0.5], [1.18, 0.74], [1.08, 0.84], [0, 0.86]], "paint": "black"},
      {"turn": [[0.42, 0.86], [0.42, 1.693]], "paint": "black"},
      {"turn": [[0.42, 1.693], [0.42, 2.527]], "paint": "yellow"},
      {"turn": [[0.42, 2.527], [0.42, 3.36], [0, 3.36]], "paint": "black"},
      {"turn": [[0.05, 3.36], [0.05, 4.6]], "paint": "black"},
      {"turn": [[0, 3.73], [0.38, 4.28], [0, 4.28]], "paint": "black"},
      {"turn": [[0, 4.35], [0.38, 4.35], [0, 4.9]], "paint": "black"}
    ]},
    "west": {"scale": 0.408, "parts": [
      {"turn": [[1.13, -0.4], [1.15, 0.42]], "paint": "hull"},
      {"turn": [[1.16, 0.42], [1.18, 0.5], [1.18, 0.74], [1.08, 0.84], [0, 0.86]], "paint": "yellow"},
      {"turn": [[0.42, 0.86], [0.42, 1.693]], "paint": "yellow"},
      {"turn": [[0.42, 1.693], [0.42, 2.527]], "paint": "black"},
      {"turn": [[0.42, 2.527], [0.42, 3.36], [0, 3.36]], "paint": "yellow"},
      {"turn": [[0.05, 3.36], [0.05, 4.6]], "paint": "black"},
      {"turn": [[0, 3.73], [0.38, 3.73], [0, 4.28]], "paint": "black"},
      {"turn": [[0, 4.35], [0.38, 4.9], [0, 4.9]], "paint": "black"}
    ]}
  },
  "topParts": {
    "ball": [
      {"turn": [[0.06, 0], [0.06, 0.2]], "paint": "black"},
      {"turn": [[0.07, 0.1], [0.16, 0.2], [0.36, 0.52], [0.43, 0.76], [0.4, 0.92], [0.26, 1.07], [0, 1.12]], "smooth": true, "paint": "top"},
      {"turn": [[0.05, 1.1], [0.05, 1.42], [0, 1.42]], "paint": "black"}
    ],
    "x": [
      {"turn": [[0.06, 0], [0.06, 0.3]], "paint": "black"},
      {"bar": [[-0.45, 0.15, 0], [0.45, 1.05, 0]], "r": 0.1, "paint": "top"},
      {"bar": [[0.45, 0.15, 0], [-0.45, 1.05, 0]], "r": 0.1, "paint": "top"},
      {"bar": [[0, 0.15, -0.45], [0, 1.05, 0.45]], "r": 0.1, "paint": "top"},
      {"bar": [[0, 0.15, 0.45], [0, 1.05, -0.45]], "r": 0.1, "paint": "top"}
    ]
  }
}
