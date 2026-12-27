# Local transformer benchmark

The transformer reads the same hash-verified May training and June validation files as the 11-class classical benchmark. July remains reserved for the final comparison. Evaluation uses the published consumer-selected product labels.

## Reproduce

Use Windows Python 3.12 and an NVIDIA GPU compatible with CUDA 12.8. Install `requirements-transformer.in` in an ignored virtual environment. Obtain the Apache-2.0 config, tokenizer files, license and safetensors weights from [DistilBERT at the pinned revision](https://huggingface.co/distilbert/distilbert-base-uncased/tree/12040accade4e8a0f71eabdb258fecc2e7e948be). Place those files in the ignored pretrained directory below. The CLI checks the pretrained weight hash and loads files locally with remote code disabled.

```powershell
python -m pip install -r requirements-transformer.in
python -m complaintiq.transformer --dataset data/processed/cfpb-2026-05-to-07-v2-all11 --pretrained output/pretrained/distilbert-12040accade4e8a0f71eabdb258fecc2e7e948be --output output/transformer-v2-512 --tracking output/mlflow --class-weight --length 512
python -m unittest discover -s tests -v
```

Use a new output directory for each fresh run. Pass `--pilot-only` to stop after profiling token lengths and throughput. By default, the full run starts only if the pilot projects at most one hour, including a 20% margin.

For an extended run, use `--epochs 20 --patience 3 --min-delta 0.001 --allow-long-run` with a new output directory. The long-run flag authorizes continuing after the pilot if the estimate exceeds one hour. Patience resets when June macro-F1 exceeds the last qualifying score by at least 0.001. The best model is selected by the highest observed macro-F1, including gains smaller than the patience threshold.

After each validated epoch, `latest.pt` atomically replaces the prior resume state. It contains model weights, AdamW and scheduler state, progress, and Python, NumPy, PyTorch, CUDA, and shuffle RNG states. `checkpoint/` holds the best model and tokenizer. After an interruption, rerun the original command with the same output directory and add `--resume`. Wait for the original process to exit first. Recovery starts after the last saved epoch, discards partial-epoch work, and links its MLflow run to the interrupted one. CUDA kernels can still introduce numerical differences across runs. Older weights-only artifacts use the separate recovery workflow.

## Method

The classification head uses the 11 manifest labels in sorted order. The checkpoint run uses 512 positions, with padding to the next multiple of eight within each batch. The 256-token pilot would cut 49.61% of June rows, while 512 cuts 16.28%. Head-tail truncation retains both the opening and closing portions of long complaints. It can lose context in the middle. The CLI supports beginning-only truncation for a future controlled comparison.

The default training run uses seed 42, AdamW at 2e-5 with .01 weight decay, 6% linear warmup followed by linear decay, clipping at norm 1, a train batch of 16, and two-step gradient accumulation. The June batch size is 32. On compatible CUDA devices the run uses BF16 autocast with FP32 loss and optimizer state. The two-epoch cap and one-epoch patience limit repeated validation comparisons. The optional class weights are inverse-frequency weights derived from May only.

The selected checkpoint is the epoch with the highest June macro-F1. The run writes aggregate output to the same local MLflow SQLite backend as the classical benchmark. It saves the selected weights and tokenizer and checks all June predictions again after reloading them. Latency uses 128 seeded batch-size-one June requests after eight warmups, with tokenization, data transfer and prediction included. It excludes artifact loading and disk I/O. GPU and classical CPU latency measurements are hardware-specific.

## Hardware, pilot and length analysis

The run used an AMD Ryzen 7 250 with 16 logical CPUs and 23.31 GiB RAM, and an NVIDIA RTX 5060 Laptop GPU with 8,151 MiB VRAM. The NVIDIA driver was 621.47. Python 3.12.10 and PyTorch 2.8.0+cu128 successfully executed a BF16 CUDA matrix multiply. More than 170 GB of disk space was free after installation.

The 512-token pilot timed 512 train and 768 validation examples after warmup. It measured 90.4 and 326.8 rows per second respectively, and projected 174.6 s of training plus 46.6 s of validation per epoch. The complete two-epoch estimate including reload verification and a 20% margin was 586.7 s. Peak allocated VRAM during the pilot was 2.82 GiB. The shorter 256-token attempt was stopped before any validation scores were produced because the observed length distribution favored 512.

| Length cap | May truncated | June truncated |
| ---: | ---: | ---: |
| 128 | 75.62% | 76.67% |
| 256 | 47.80% | 49.61% |
| 384 | 26.85% | 28.79% |
| 512 | 15.33% | 16.28% |

Untruncated token counts include special tokens. May median and p95 were 245 and 822. June median and p95 were 254 and 843.

| Product | May truncated at 512 | June truncated at 512 |
| --- | ---: | ---: |
| Checking or savings account | 14.04% | 16.37% |
| Credit card | 17.88% | 17.72% |
| Credit reporting or other personal consumer reports | 11.56% | 11.75% |
| Debt collection | 11.97% | 12.59% |
| Debt or credit management | 15.33% | 10.42% |
| Money transfer, virtual currency, or money service | 13.43% | 14.44% |
| Mortgage | 27.89% | 28.06% |
| Payday loan, title loan, personal loan, or advance loan | 12.35% | 14.02% |
| Prepaid card | 8.70% | 9.95% |
| Student loan | 17.49% | 18.75% |
| Vehicle loan or lease | 19.23% | 20.08% |
