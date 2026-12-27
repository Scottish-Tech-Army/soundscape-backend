# Parameters in use
export PREFIX=a04
export RG=android04
export REGION=westeurope

# Whether to use SPOT VMS
export USE_SPOT=true

# Globally unique names, used in both bicep and in scripts
# A good way to generate this is "date | md5sum | head -c 20 && echo"
export UNIQUESTRING=9cf07a7f610487d10734

# Names of export and tiles storage buckets
export EXTRACTS_BUCKET=extracts
export PMTILES_BUCKET=pmtiles

# Area to use - should normally be "monaco" or "planet"
export AREA=planet

# Subscription to use.
export SUBSCRIPTION=9ff2d6b4-099b-4370-9629-6f490b4ac356
