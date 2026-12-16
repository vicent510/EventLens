# B · Process sequences with a from-scratch GRU

**Question.** Was this process start expected, given the recent history of its host?
**Scored unit.** One process start. **Code.** [`src/eventlens/models/gru.py`](../../src/eventlens/models/gru.py),
[`src/eventlens/telemetry.py`](../../src/eventlens/telemetry.py)

## Self-supervised objective

No labels exist for processes. Instead the model learns the host's routine by predicting the
next process that starts on a host from the previous seconds in which that host was active. The
**surprise** of an observed start is its negative log-likelihood:

```math
\text{surprise}(p) = -\log P_\theta(\text{process} = p \mid \text{host history before } t)
```

Attack tooling (`psexesvc.exe` appearing on a file server, `procdump.exe` on a workstation) is
surprising for the host on which it appears, even when the process name is common elsewhere.

## Inputs

* **Context.** For every host the last 32 *active seconds* within the previous 6 hours are kept
  (`RollingProcesses`). All starts of one second form a *bag* (up to 8 tokens) and the step also
  carries `log1p(Δt)/10`, the time since the host's previous active second. The model reads the
  last 16 steps.
* **Vocabulary.** The 256 most frequent process names of the training sample, ordered by
  frequency with lexicographic tie-breaking. Index 0 is padding, index 1 is `UNK`; the
  long tail maps to `UNK` both in training and scoring, and the out-of-vocabulary rate is
  reported separately so the tail cannot hide.
* **Simultaneous starts** of the same second share one context and one prediction; the bag of
  that second only becomes context for later seconds.

## Architecture

| Layer | Shape | Detail |
| --- | --- | --- |
| Embedding | vocabulary + 2 → 16 | Mean of the embeddings in the bag of each second |
| Step input | 16 + 1 = 17 | Bag embedding and the scaled time gap |
| GRU cell | 17 → hidden 32 | Hand-written gates, padded steps leave the state untouched |
| Output | 32 → vocabulary + 1 | Linear logits, `log_softmax` (`UNK` is a predictable class, padding is not) |

Gate equations, with `⊙` the element-wise product (Cho et al., 2014):

```math
\begin{aligned}
r_t &= \sigma(W_r x_t + U_r h_{t-1} + b_r) \\
z_t &= \sigma(W_z x_t + U_z h_{t-1} + b_z) \\
\tilde h_t &= \tanh(W_n x_t + U_n (r_t \odot h_{t-1}) + b_n) \\
h_t &= z_t \odot h_{t-1} + (1 - z_t) \odot \tilde h_t
\end{aligned}
```

`z_t` is the share of the previous state that is kept. A padded step (no process in the bag)
keeps `h_t = h_{t−1}` through a mask, which makes left-padding of short sequences exact.

## Backpropagation through time, by hand

`ProcessGRU.loss_and_gradients` records a tape of every step (`tokens, weights, mask, x, h_{t−1},
r, z, h̃`) during the forward pass and walks it backwards. For the cross-entropy loss the output
gradient is `softmax − onehot`; then, per step, with `δh` the gradient reaching `h_t`:

```math
\begin{aligned}
\delta\tilde h &= \delta h \odot (1 - z) \odot (1 - \tilde h^2) \\
\delta z &= \delta h \odot (h_{t-1} - \tilde h) \odot z(1-z) \\
\delta (r\odot h_{t-1}) &= \delta\tilde h\, U_n^\top, \qquad \delta r = \delta(r\odot h_{t-1}) \odot h_{t-1} \odot r(1-r) \\
\delta h_{t-1} &= \delta h \odot z + \delta(r\odot h_{t-1}) \odot r + \delta r\, U_r^\top + \delta z\, U_z^\top
\end{aligned}
```

Gradients of `W`, `U` and `b` of each gate accumulate as outer products with `x_t` and
`h_{t−1}` (or `r ⊙ h_{t−1}` for the candidate). The input gradient is scattered back into the
embedding rows of the bag with `np.add.at`, weighted by each token's share of the mean. Masked
steps pass `δh` straight through.

## Training

* **Data.** A reservoir of `(context, next process)` examples from the fit period, retrained from
  scratch at every chronological cut (expanding window).
* **Optimiser.** Adam (β₁ 0.9, β₂ 0.999, ε 1e‑8) with decoupled weight decay 1e‑4, learning rate
  4e‑3, mini-batches of 64, global gradient-norm clipping at 1
  ([`optimization.py`](../../src/eventlens/models/optimization.py)).
* **Early stopping.** The last 15 % of the reservoir *in time* is a held-out set; training runs
  for up to 5 epochs and restores the parameters of the best held-out loss (patience 2).
  Shuffling happens only inside the fit part, so the validation split is never mixed with the
  past.

## Outputs

For every 5-minute window and host the replay stores how many starts were scored, the maximum
and mean surprise and the OOV rate. These become context features of the destination host in
the fusion model. The report gives NLL, perplexity `exp(NLL)`, top‑1 accuracy and OOV rate per
period, next to a **Laplace-smoothed frequency baseline** computed on the same vocabulary and
examples, so the value of sequence modelling is measured rather than assumed.

## Verification

`tests/test_models.py::test_gru_gradient_and_learnable_sequence`:

* compares the analytical gradient of a gate bias with a central finite difference
  (`(L(θ+ε) − L(θ−ε)) / 2ε`, ε = 1e‑3) to three decimal places;
* trains on a deterministic sequence and requires the loss to drop by more than half.
