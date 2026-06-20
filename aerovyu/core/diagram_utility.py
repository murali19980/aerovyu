import json
from typing import Dict, List, Any, Tuple

# Default nodes for standard AeroVyu architecture flow
DEFAULT_NODES = [
    {"id": "telegram", "label": "Telegram Bot", "x": 80, "y": 200, "shape": "rect"},
    {"id": "kernel", "label": "AeroVyu Kernel", "x": 350, "y": 200, "shape": "circle"},
    {"id": "agents", "label": "Specialist Agents", "x": 620, "y": 200, "shape": "rect"},
    {"id": "database", "label": "SQLite Database", "x": 350, "y": 380, "shape": "database"}
]

DEFAULT_EDGES = [
    {"source": "telegram", "target": "kernel", "label": "User requests", "style": "gradient"},
    {"source": "kernel", "target": "agents", "label": "Dispatched tasks", "style": "dashed"},
    {"source": "agents", "target": "database", "label": "Store metadata", "style": "gradient"},
    {"source": "kernel", "target": "database", "label": "Health checks", "style": "chevron"}
]


class DiagramUtility:
    """DiagramUtility generates highly aesthetic, premium animated SVGs for system architecture flows."""

    @staticmethod
    def generate_flow_line(start: Tuple[float, float], end: Tuple[float, float], style: str = "gradient") -> str:
        """Returns an SVG path representing an animated flow line between two coordinates."""
        x1, y1 = start
        x2, y2 = end
        
        # Calculate intermediate control points for a smooth cubic bezier curve
        dx = x2 - x1
        dy = y2 - y1
        cx1 = x1 + dx * 0.4
        cy1 = y1
        cx2 = x1 + dx * 0.6
        cy2 = y2
        
        path_d = f"M {x1} {y1} C {cx1} {cy1}, {cx2} {cy2}, {x2} {y2}"
        
        if style == "gradient":
            cls = "flow-line gradient-line"
        elif style == "dashed":
            cls = "flow-line dashed-line"
        elif style == "chevron":
            cls = "flow-line chevron-line"
        else:
            cls = "flow-line"

        return f'<path d="{path_d}" class="{cls}" />'

    @classmethod
    def generate_animated_svg(cls, nodes: List[Dict[str, Any]] = None, edges: List[Dict[str, Any]] = None, title: str = "AeroVyu Architecture Flow") -> str:
        """Generates a complete, beautiful HTML/SVG document string with animation styles."""
        nodes = nodes or DEFAULT_NODES
        edges = edges or DEFAULT_EDGES

        # Node index mapping
        node_map = {n["id"]: n for n in nodes}

        svg_content = []
        svg_content.append(f'<svg width="750" height="500" viewBox="0 0 750 500" xmlns="http://www.w3.org/2000/svg" style="background-color: #0F172A; border-radius: 12px; box-shadow: 0 10px 30px rgba(0,0,0,0.5);">')
        
        # Definitions (gradients, markers, filters)
        svg_content.append("""  <defs>
    <linearGradient id="nodeGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#4F46E5" />
      <stop offset="100%" stop-color="#7C3AED" />
    </linearGradient>
    <linearGradient id="kernelGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#EC4899" />
      <stop offset="100%" stop-color="#8B5CF6" />
    </linearGradient>
    <linearGradient id="dbGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#10B981" />
      <stop offset="100%" stop-color="#059669" />
    </linearGradient>
    <linearGradient id="lineGrad" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#3B82F6" />
      <stop offset="50%" stop-color="#8B5CF6" />
      <stop offset="100%" stop-color="#EC4899" />
    </linearGradient>
    <filter id="shadow" x="-20%" y="-20%" width="140%" height="140%">
      <feDropShadow dx="0" dy="8" stdDeviation="6" flood-color="#000000" flood-opacity="0.4"/>
    </filter>
  </defs>""")

        # CSS Stylesheet
        svg_content.append("""  <style>
    .node-text { font-family: 'Inter', 'Outfit', sans-serif; fill: #F8FAFC; font-weight: 600; font-size: 13px; text-anchor: middle; }
    .title-text { font-family: 'Outfit', 'Inter', sans-serif; fill: #F1F5F9; font-weight: bold; font-size: 16px; text-anchor: middle; letter-spacing: 1px; }
    .edge-text { font-family: 'Inter', sans-serif; font-size: 10px; fill: #64748B; text-anchor: middle; font-weight: 500; }
    
    .flow-line { fill: none; stroke-width: 2.5; filter: drop-shadow(0px 2px 4px rgba(0,0,0,0.3)); }
    .gradient-line { stroke: url(#lineGrad); stroke-dasharray: 6, 6; animation: dash-flow 25s linear infinite; }
    .dashed-line { stroke: #8B5CF6; stroke-dasharray: 8, 8; animation: dash-flow 20s linear infinite; }
    .chevron-line { stroke: #10B981; stroke-dasharray: 12, 6; animation: dash-flow 15s linear infinite; }
    
    @keyframes dash-flow {
      to {
        stroke-dashoffset: -1000;
      }
    }
    
    .pulse-glow { animation: pulse-glow-anim 3s ease-in-out infinite; }
    @keyframes pulse-glow-anim {
      0%, 100% { opacity: 0.2; transform: scale(1.0); }
      50% { opacity: 0.5; transform: scale(1.15); }
    }
    
    .hover-grow { transition: transform 0.3s ease; }
    .hover-grow:hover { transform: scale(1.05); }
  </style>""")

        # Title
        svg_content.append(f'  <text x="375" y="40" class="title-text">{title}</text>')

        # Render edges (behind nodes)
        for edge in edges:
            src = node_map.get(edge["source"])
            tgt = node_map.get(edge["target"])
            if not src or not tgt:
                continue
            
            # Draw flow line
            start_coord = (src["x"], src["y"])
            end_coord = (tgt["x"], tgt["y"])
            svg_content.append(f"  {cls.generate_flow_line(start_coord, end_coord, edge.get('style', 'gradient'))}")
            
            # Label in the middle
            mid_x = (src["x"] + tgt["x"]) / 2
            mid_y = (src["y"] + tgt["y"]) / 2 - 10
            svg_content.append(f'  <rect x="{mid_x - 50}" y="{mid_y - 12}" width="100" height="18" fill="#0F172A" rx="4" opacity="0.8" />')
            svg_content.append(f'  <text x="{mid_x}" y="{mid_y}" class="edge-text">{edge["label"]}</text>')

        # Render nodes
        for node in nodes:
            x, y, label, shape = node["x"], node["y"], node["label"], node["shape"]
            
            # Node group
            svg_content.append(f'  <g transform="translate({x}, {y})" class="hover-grow" style="cursor: pointer;">')
            
            if shape == "circle":
                # Pulsing outer ring
                svg_content.append(f'    <circle cx="0" cy="0" r="42" fill="url(#kernelGrad)" opacity="0.3" class="pulse-glow" style="transform-origin: 0px 0px;" />')
                svg_content.append(f'    <circle cx="0" cy="0" r="32" fill="url(#kernelGrad)" filter="url(#shadow)" />')
                svg_content.append(f'    <text x="0" y="4" class="node-text">{label}</text>')
            elif shape == "database":
                # Cylinder/Database look
                svg_content.append(f'    <path d="M -40 -20 L -40 20 C -40 30, 40 30, 40 20 L 40 -20 C 40 -10, -40 -10, -40 -20 Z" fill="url(#dbGrad)" filter="url(#shadow)" />')
                svg_content.append(f'    <ellipse cx="0" cy="-20" rx="40" ry="10" fill="#10B981" />')
                svg_content.append(f'    <text x="0" y="5" class="node-text" style="font-size: 11px;">{label}</text>')
            else: # rect
                svg_content.append(f'    <rect x="-60" y="-20" width="120" height="40" rx="8" fill="url(#nodeGrad)" filter="url(#shadow)" />')
                svg_content.append(f'    <text x="0" y="5" class="node-text">{label}</text>')
                
            svg_content.append('  </g>')

        svg_content.append('</svg>')
        return "\n".join(svg_content)
