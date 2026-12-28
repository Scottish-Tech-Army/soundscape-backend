# Google Analytics access

This guide is for the administrator who connects our Azure deployment to Google Analytics, so that it can collect usage data for the Android and iOS apps. Follow it once, when setting up the [usage metrics](architecture.md#usage-metrics-architecture), and use the last section to replace the key.

The apps report to a Google Analytics 4 (GA4) *property*, which is Google's name for one set of analytics data. Our function app reads it as a Google *service account*, an identity for software rather than a person. The service account proves who it is with a key: a JSON file that you create here and store in Azure Key Vault.

## What you need

- **The Administrator role on the GA4 property.** The property ID is `GA4_PROPERTY_ID` in `config/shared-cfg.sh`.

- **The Owner role on a Google Cloud project**, to hold the service account. Any project will do; it need not be the one that the apps use.

    Some Google organisations do not allow keys to be created, including by default any organisation created since May 2024. If yours is one of them, ask its administrator for an exception to the policy `iam.disableServiceAccountKeyCreation`, or use a project outside the organisation.

- **Access to our Azure subscription** as the operator who last ran `metricsdeploy.sh`, which gives that person permission to add the key to its own Key Vault. The metrics resource group must [already be deployed](infradeploy.md#usage-metrics-resource-group-deployment).

- **Python 3.14 or later**, to check the key.

## Create the Service Account

In the [Google Cloud console](https://console.cloud.google.com/), with your project selected at the top of the page:

- Enable the API. Go to `APIs & Services → Library`, search for `Google Analytics Data API`, open it and click `Enable`.

- Go to `IAM & Admin → Service Accounts` and click `Create service account`.

    - Give it a name, such as `soundscape-metrics-reader`, and click `Create and continue`.

    - Do not give it any roles. It needs none in this project. Click `Done`.

- Copy the service account's email address from the list. It ends in `.iam.gserviceaccount.com`.

- Click on the service account, then `Keys → Add key → Create new key`. Choose `JSON` and click `Create`. Your browser downloads the key file.

**Anyone with this file can read our analytics data.** Do not email it or put it in a repository.

## Give the Service Account access to the analytics data

In [Google Analytics](https://analytics.google.com/), with the GA4 property selected:

- Go to `Admin → Property → Property access management`.

- Click the `+` button, then `Add users`.

- Enter the service account's email address, and untick `Notify new users by email`.

- Choose the `Viewer` role, which is read-only, and click `Add`.

Add it to this property only, not to the whole Google Analytics account. You can ignore a message on the `Account access management` page saying that you do not have permission to manage the account's users.

### If Google rejects the email address

Google Analytics may say `This email doesn't match a Google Account`, even though the address is correct. If so, add the service account through Google's API instead:

- Open the API's [`properties.accessBindings.create`](https://developers.google.com/analytics/devguides/config/admin/v1/rest/v1alpha/properties.accessBindings/create) page, and find the `Try it!` panel.

- Set `parent` to `properties/<property ID>`, using the value of `GA4_PROPERTY_ID`.

- Set the request body to:

    ~~~json
    {
      "user": "<service account email address>",
      "roles": ["predefinedRoles/viewer"]
    }
    ~~~

- Under the credentials, tick `Google OAuth 2.0` and untick `API key`. The request fails if `API key` is ticked.

- Click `Execute`, and sign in as an Administrator of the property. A `200` response means that it worked.

## Check the key is valid

Do this before going near Azure, as mistakes are easier to see here. From the root of this repository:

~~~bash
. config/shared-cfg.sh
python3 -m venv .venv
.venv/bin/pip install -r src/usagemetrics/requirements.txt
.venv/bin/python src/usagemetrics/getappmetrics.py --property ${GA4_PROPERTY_ID} --key-file <key file> --streams
~~~

This lists the apps that have reported to the property in the last 28 days. An error that includes `HTTP 403` means that either the API is not enabled or the service account is not a Viewer of the property; the message says which. New access can take a few minutes to work.

Run it again without `--streams` to see the usage data itself.

## Store the key in Azure

- Open the key file in a text editor and copy everything in it.

- In the [Azure portal](https://portal.azure.com), go to the `soundscape-metrics` resource group and open the Key Vault whose name starts with `metga4kv`. The other one is for database passwords.

- Go to `Objects → Secrets` and click `Generate/Import`.

    - Set the name to `ga4-service-account-key`.

    - Paste the contents of the key file as the secret value. The portal may run the lines together, which does no harm.

    - Click `Create`.

- Open the `usagemetrics-*` function app in the same resource group, and click `Restart` so that it picks up the key.

- Check that the function app can read the key. Go to `Settings → Environment variables`, and find `GA4_SERVICE_ACCOUNT_KEY`. Its source should be `Key vault`, with a green tick. If it shows an error, check the name of the secret, then restart the function app and look again after a few minutes.

- Delete the key file from your computer, including from your downloads folder and wastebasket.

If this is the first time that you have set up access, now [load past app usage data](infradeploy.md#usage-metrics-resource-group-deployment).

## Replace the key

Do this if you need to rotate the key. Google's keys do not expire by default.

- In the Google Cloud console, create a new key for the same service account, as [above](#create-the-service-account). Unless it has been exposed, leave the old key in place for now.

- [Check the new key](#check-the-key-is-valid).

- In the Azure portal, open the `ga4-service-account-key` secret in the `metga4kv*` Key Vault and click `New version`. Paste in the contents of the new key file and click `Create`.

- Restart the `usagemetrics-*` function app, so that it picks up the new key. Otherwise it may take up to 24 hours.

- In the Google Cloud console, delete the old key, if you have not already.

- Delete the key file from your computer.
