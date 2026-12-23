#!/bin/bash

qemu-system-x86_64 \
  -m 2048 \
  -hda debian-i386-damon.qcow2 \
  -netdev user,id=net0,hostfwd=tcp::2222-:22 \
  -device e1000,netdev=net0 \
  -vga std
