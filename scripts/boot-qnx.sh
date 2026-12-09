#!/bin/bash
# Boot the QNX 8.0 QEMU image directly. Do NOT use `mkqnximage --run`:
# in our setup it rebuilds the image and fails. Stop QEMU with Ctrl+A then x.
cd ~/qnx800/images/qemu/qemu
qemu-system-x86_64 -smp 4 --enable-kvm --cpu host -m 4G \
  -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 \
  -netdev user,id=net0,hostfwd=tcp::2222-:22 -device virtio-net-pci,netdev=net0 \
  -kernel output/ifs.bin -serial mon:stdio -nographic \
  -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-pci,rng=rng0
