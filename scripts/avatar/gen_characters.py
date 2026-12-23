"""Generate test characters from the shared template (one GPU, fp16). Runs on Colab/Kaggle, not on the user's Mac.

  python gen_characters.py characters.json OUT_DIR
"""
import json
from pathlib import Path
import sys

import torch
from diffusers import EulerAncestralDiscreteScheduler, StableDiffusionXLPipeline


def main(spec_path, out_dir):
    spec = json.loads(Path(spec_path).read_text())
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pipe = StableDiffusionXLPipeline.from_pretrained(spec['model'], torch_dtype=torch.float16, use_safetensors=True)
    pipe.scheduler = EulerAncestralDiscreteScheduler.from_config(pipe.scheduler.config)
    pipe.to('cuda')
    width, height = spec['size']
    for name, character in spec['characters'].items():
        prompt = spec['template'].format(**character)
        for seed in character['seeds']:
            path = out / f'{name}-{seed}.png'
            if path.exists():
                continue
            pipe(prompt, negative_prompt=spec['negative'], width=width, height=height, num_inference_steps=28,
                 guidance_scale=5.0, generator=torch.Generator('cuda').manual_seed(seed)).images[0].save(path)
            print('saved', path, flush=True)
    print('GEN-DONE', flush=True)


if __name__ == '__main__':
    main(*sys.argv[1:])
