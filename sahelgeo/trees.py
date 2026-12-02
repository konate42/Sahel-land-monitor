import math
import re
from .recipes import GEE_FEATURES

def parse_tree(text):
    nodes={}
    pattern=r'\s*(\d+)\)\s+(\S+)\s+\d+\s+\S+\s+(\d+)\s+\([^)]*\)\s*(\*)?\s*'
    for line in text.splitlines():
        match=re.fullmatch(pattern,line)
        if not match and re.match(r'\s*\d+\)',line):raise ValueError('Unsupported exported node')
        if match:
            index,condition,prediction,leaf=match.groups()
            if int(index) in nodes or not 0<=int(prediction)<=4:raise ValueError('Invalid exported node')
            nodes[int(index)]={'condition':condition,'prediction':int(prediction),'leaf':bool(leaf)}
    if 1 not in nodes:raise ValueError('Unsupported exported tree root')
    for index,node in nodes.items():
        if node['leaf']:continue
        left=nodes[2*index]['condition'];right=nodes[2*index+1]['condition']
        split=re.fullmatch(r'(\w+)<=([-+\d.eE]+)',left)
        if split is None or split[1] not in GEE_FEATURES or not math.isfinite(float(split[2])) or right!=split[1]+'>'+split[2]:raise ValueError('Unsupported exported split')
        node.update(feature=split[1],threshold=float(split[2]))
    return nodes


