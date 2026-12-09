-- The service may set a person's name: POST /people gives the employee ID, the name and a photo
-- (fastpipe/service/bridge.py). Until now fp_service could only add a person, under the employee ID as the name.
GRANT UPDATE (name) ON people TO fp_service;
