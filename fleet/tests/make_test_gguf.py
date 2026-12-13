"""Write a small random-weight llama GGUF for test_local_inference_real.py. Its output is noise.

usage: python3 make_test_gguf.py LLAMA_CPP_SOURCE_DIR OUTPUT.gguf   (needs numpy)
The tokenizer comes from the vocabulary-only file llama.cpp ships for its own tests.
"""
import sys
sys.path.insert(0, sys.argv[1] + "/gguf-py")
import numpy as np, gguf
r = gguf.GGUFReader(sys.argv[1] + "/models/ggml-vocab-llama-spm.gguf")
def get(k): return r.get_field(k).contents()
w = gguf.GGUFWriter(sys.argv[2], "llama")
toks = get("tokenizer.ggml.tokens"); n = len(toks)
dim, heads, ff = 256, 4, 512   # large enough that 400 tokens outlast the cancel poll
w.add_context_length(512); w.add_embedding_length(dim); w.add_block_count(1); w.add_feed_forward_length(ff)
w.add_head_count(heads); w.add_head_count_kv(heads); w.add_layer_norm_rms_eps(1e-5); w.add_rope_dimension_count(dim // heads)
w.add_tokenizer_model(get("tokenizer.ggml.model")); w.add_token_list(toks)
w.add_token_scores(get("tokenizer.ggml.scores")); w.add_token_types(get("tokenizer.ggml.token_type"))
w.add_bos_token_id(1); w.add_eos_token_id(2); w.add_unk_token_id(0)
w.add_chat_template("{% for m in messages %}<|{{ m.role }}|>{{ m.content }}\n{% endfor %}{% if add_generation_prompt %}<|assistant|>{% endif %}")
rng = np.random.default_rng(1)
def t(name, *shape): w.add_tensor(name, (rng.standard_normal(shape) * 0.05).astype(np.float32))
t("token_embd.weight", n, dim); t("output_norm.weight", dim); t("output.weight", n, dim)
for s in ("attn_norm", "ffn_norm"): t("blk.0.%s.weight" % s, dim)
for s in ("attn_q", "attn_k", "attn_v", "attn_output"): t("blk.0.%s.weight" % s, dim, dim)
t("blk.0.ffn_gate.weight", ff, dim); t("blk.0.ffn_up.weight", ff, dim); t("blk.0.ffn_down.weight", dim, ff)
w.write_header_to_file(); w.write_kv_data_to_file(); w.write_tensors_to_file(); w.close()
