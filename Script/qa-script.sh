#!/bin/bash
timestamp=$(date +%Y%m%d%H%M%S)
 
# Take backup of existing deployment
if [ -d /datadrive/datascience/ctm_voicebot/ ]; then
   sudo mv /datadrive/datascience/ctm_voicebot/ /datadrive/datascienceBackupCICD/ctm_voicebot_${timestamp}
fi
 
sudo mkdir -p /datadrive/datascience/ctm_voicebot/
 
# Unzip new deployment package
sudo unzip -o ctm_voicebot.zip -d /datadrive/datascience/ctm_voicebot/
 
# Move .venv from backup to new deployment
if [ -d /datadrive/datascienceBackupCICD/ctm_voicebot_${timestamp}/.venv ]; then
    sudo cp -r /datadrive/datascienceBackupCICD/ctm_voicebot_${timestamp}/.venv /datadrive/datascience/ctm_voicebot/
fi
 
# Move script from backup to new deployment
if [ -f /datadrive/datascienceBackupCICD/ctm_voicebot_${timestamp}/.env ]; then
    sudo cp -r /datadrive/datascienceBackupCICD/ctm_voicebot_${timestamp}/.env /datadrive/datascience/ctm_voicebot/
fi


if [ -f /datadrive/datascienceBackupCICD/ctm_voicebot_${timestamp}/logs ]; then
    sudo cp -r /datadrive/datascienceBackupCICD/ctm_voicebot_${timestamp}/logs /datadrive/datascience/ctm_voicebot/
fi
 
# Set permissions
sudo chmod -R 777 /datadrive/datascience/ctm_voicebot/
 
 
sudo systemctl restart ctm_voicebot.service
 
 
sudo systemctl reload nginx.service