#!/bin/sh
cd ~/MagicMirror
# Use software composition: this Pi's V3D path corrupts ordinary text when
# the assistant canvas animates. Native lifecycle tests cover this setting.
MM_MODULES_DIR=modules MM_CUSTOMCSS_FILE=css/custom.css ELECTRON_ENABLE_GPU=0 DISPLAY=:0 npm start
