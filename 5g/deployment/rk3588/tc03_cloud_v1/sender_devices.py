"""Allowlisted sender identities for TC03 and TC04."""

SENDERS = {
    '206': {'lan':'192.168.50.206', 'radio':'192.168.2.206', 'wg':'10.0.0.4'},
    '213': {'lan':'192.168.50.213', 'radio':'192.168.2.213', 'wg':'10.0.0.213'},
}


def sender_id(settings):
    selected = settings.get('sender_device', '206')
    if selected not in SENDERS:
        raise ValueError('Sender must be 206 or 213')
    return selected


def sender_folder(settings):
    return 'sender'+sender_id(settings)


def data_sender_folder(dataset):
    # Existing collections identify their 206 sender by directory name.
    if (dataset/'sender213/config.json').is_file():
        if (dataset/'sender206/config.json').is_file():
            raise ValueError('Dataset contains two sender configurations')
        return dataset/'sender213'
    return dataset/'sender206'
