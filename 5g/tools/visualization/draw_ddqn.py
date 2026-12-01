
from graphviz import Digraph
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = PROJECT_ROOT / 'experiments' / 'new_runs' / 'plots' / 'architecture'
"""
dot = Digraph(comment='DDQN Architecture')
dot.node('RM', 'Replay Memory', shape='cylinder')
dot.node('Online', 'Online Q-Net(θ)', shape='box')
dot.node('Target', 'Target Q-Net(θ⁻)', shape='box')
dot.node('Env', 'UAV Environment', shape='box')
dot.edges([('RM', 'Online'), ('Online', 'Env'), ('Env', 'RM'), ('Online', 'Target')])
dot.render('ddqn_arch.gv', view=True)
"""


# Create a directed graph, set global attributes (black background, white font, clean style)
dot = Digraph(comment='Complete DDQN Architecture Diagram',
              graph_attr={'bgcolor': 'black', 'fontcolor': 'white', 'layout': 'dot'},
              node_attr={'shape': 'box', 'color': 'white', 'style': 'filled', 'fillcolor': '#2E3440'},
              edge_attr={'color': 'white'})

# ========== 1. Define Nodes ==========
# Replay Memory
dot.node('RM', 'Replay Memory\n<s, a, r, s\', done>', shape='cylinder', fillcolor='#3B4252')
# Online Q-Network (Input, Hidden Layer, Output)
dot.node('Online_In', 'State Input\nState(s)', shape='oval', fillcolor='#4C566A')
dot.node('Online_Hidden', 'Online Q-Net(θ)\nFeature Extraction / Hidden Layers', fillcolor='#434C5E')
dot.node('Online_Out', 'Action Value Output\nQ(s, a; θ)', shape='oval', fillcolor='#4C566A')
# Target Q-Network (Input, Hidden Layer, Output)
dot.node('Target_In', 'State Input\nState(s\')', shape='oval', fillcolor='#4C566A')
dot.node('Target_Hidden', 'Target Q-Net(θ⁻)\nFeature Extraction / Hidden Layers', fillcolor='#434C5E')
dot.node('Target_Out', 'Target Value Output\nQ(s\', a\'; θ⁻)', shape='oval', fillcolor='#4C566A')
# Action Selection & Environment
dot.node('Action', 'Action Selection\nε-Greedy Policy\nSelect Action a', fillcolor='#434C5E')
dot.node('Env', 'Environment\nOutputs r, s\', done', fillcolor='#434C5E')
# Loss Calculation & Optimization
dot.node('Loss', 'Loss Calculation\nLoss = (Q_target - Q_current)²', fillcolor='#434C5E')
dot.node('Optimize', 'Optimizer\nUpdate Online Q-Net Parameters θ', fillcolor='#434C5E')
# Parameter Synchronization
dot.node('Sync', 'Parameter Sync\nθ⁻ ← θ (Periodic Copy)', fillcolor='#434C5E')

# ========== 2. Define Edges (Data Flow) ==========
# Replay Memory -> Online Q-Network
dot.edge('RM', 'Online_In', label='Sample Experience (s, a, r, s\', done)')
# Online Q-Network Pipeline
dot.edge('Online_In', 'Online_Hidden')
dot.edge('Online_Hidden', 'Online_Out')
# Online Q Output -> Action Selection
dot.edge('Online_Out', 'Action', label='Q(s, a; θ)')
# Action Selection -> Environment
dot.edge('Action', 'Env', label='Execute Action a')
# Environment -> Replay Memory
dot.edge('Env', 'RM', label='Store Experience (s, a, r, s\', done)')
# Environment -> Target Q-Network (Next State s')
dot.edge('Env', 'Target_In', label='Feedback s\'')

# Target Q-Network Pipeline
dot.edge('Target_In', 'Target_Hidden')
dot.edge('Target_Hidden', 'Target_Out')
# Target Q Output -> Loss Calculation (Target Value)
dot.edge('Target_Out', 'Loss', label='Q_target = r + γ·Q(s\', argmax Q(s\',a;θ); θ⁻)')
# Online Q Output -> Loss Calculation (Current Value)
dot.edge('Online_Out', 'Loss', label='Q_current = Q(s, a; θ)')
# Loss -> Optimizer
dot.edge('Loss', 'Optimize')
# Optimizer -> Online Q-Network (Update θ)
dot.edge('Optimize', 'Online_Hidden', label='Backprop to Update θ')
# Online Q-Network -> Parameter Sync (Periodic θ -> θ⁻ Copy)
dot.edge('Online_Hidden', 'Sync', label='Periodic Sync θ → θ⁻')
dot.edge('Sync', 'Target_Hidden')

# ========== 3. Render and Generate Image ==========
# Generate gv file and render as PNG (can also use pdf, etc.)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
dot.render(str(OUTPUT_DIR / 'ddqn_full_arch_en.gv'), format='png', view=True)
