#!/usr/bin/env python3
"""Download Fashion-MNIST, verify it, and make the 14x14 4-bit version NeuroCore uses.

Source: github.com/zalandoresearch/fashion-mnist (MIT License, (c) 2017 Zalando SE).
The MD5 checksums are the ones published in that repository's README.

Output: compiler/fashion/data/fashion14.npz  (not committed; ~3 MB)
  Xtr (60000 x 196 uint8, 0..15), ytr, Xte (10000 x 196), yte
  28x28 -> 14x14 by 2x2 averaging, then 0..255 -> 0..15 (round(mean / 17)).
Needs numpy.  Usage: python3 compiler/fashion/fetch_fashion.py
"""
import gzip, hashlib, os, sys, urllib.request
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
URL = "https://raw.githubusercontent.com/zalandoresearch/fashion-mnist/master/data/fashion/"
FILES = {
    "train-images-idx3-ubyte.gz": "8d4fb7e6c68d591d4c3dfef9ec88bf0d",
    "train-labels-idx1-ubyte.gz": "25c81989df183df01b3e8a0aad5dffbe",
    "t10k-images-idx3-ubyte.gz":  "bef4ecab320f06d8554ea6380940ec79",
    "t10k-labels-idx1-ubyte.gz":  "bb300cfdad3c16e7a12a480ee83cd310",
}
CLASSES = ["T-shirt/top", "Trouser", "Pullover", "Dress", "Coat",
           "Sandal", "Shirt", "Sneaker", "Bag", "Ankle boot"]

def get(name):
    path = os.path.join(DATA, name)
    if not os.path.exists(path):
        print("downloading", name); urllib.request.urlretrieve(URL + name, path)
    md5 = hashlib.md5(open(path, "rb").read()).hexdigest()
    if md5 != FILES[name]:
        sys.exit(f"{name}: MD5 {md5} does not match the published {FILES[name]}")
    return gzip.open(path, "rb").read()

def images(raw):
    n = int.from_bytes(raw[4:8], "big")
    x = np.frombuffer(raw, np.uint8, offset=16).reshape(n, 28, 28).astype(np.float64)
    x14 = x.reshape(n, 14, 2, 14, 2).mean(axis=(2, 4))
    return np.clip(np.round(x14 / 17.0), 0, 15).astype(np.uint8).reshape(n, 196)

def labels(raw): return np.frombuffer(raw, np.uint8, offset=8).copy()

if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    Xtr, ytr = images(get("train-images-idx3-ubyte.gz")), labels(get("train-labels-idx1-ubyte.gz"))
    Xte, yte = images(get("t10k-images-idx3-ubyte.gz")), labels(get("t10k-labels-idx1-ubyte.gz"))
    out = os.path.join(DATA, "fashion14.npz")
    np.savez_compressed(out, Xtr=Xtr, ytr=ytr, Xte=Xte, yte=yte)
    print(f"checksums OK; wrote {os.path.relpath(out)}: train {Xtr.shape}, test {Xte.shape}, pixels 0..{Xtr.max()}")
