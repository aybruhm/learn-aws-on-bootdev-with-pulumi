.PHONY: connect_to_ec2

connect_to_ec2:
	ssh -i ~/.ssh/patientping-key ec2-user@$(shell pulumi stack output ec2_eip_public_ip)
