#
# Builder docker
#

FROM python:3.14-alpine AS builder

# NOTE: git is required to get the "hatch-vcs" plugin to work and produce the _optolink2mqtt_version.py file
RUN apk add build-base linux-headers git

WORKDIR /build
RUN python -m pip install --upgrade pip
RUN pip install build
COPY requirements.txt ./
RUN pip install --target=/build/deps -r requirements.txt

# copy the whole git checkout, not just the files the wheel needs: hatch-vcs takes the
# version from git, and any tracked file missing here would make the tree look dirty,
# turning e.g. "2.0.0" into "2.0.0.post1.dev0+g<hash>.d<date>".
# .dockerignore keeps out only untracked files (virtualenvs, caches, build outputs).
COPY . ./
RUN python -m build --wheel --outdir /build/wheel


#
# Production docker
#

FROM python:3.14-alpine

# timezone database, needed by the 'optolink.timezone' setting (zoneinfo)
RUN apk add --no-cache tzdata

ARG USERNAME=optolink2mqtt
LABEL org.opencontainers.image.source=https://github.com/f18m/optolink2mqtt

WORKDIR /opt/optolink2mqtt

# copy the dependencies from the builder stage
COPY --from=builder /build/deps ./deps/

# copy all source code
COPY src/optolink2mqtt/*.py ./src/

# copy the version file produced by hatch-vcs plugin from the builder stage:
COPY --from=builder /build/src/optolink2mqtt/_optolink2mqtt_version.py ./src/

RUN mkdir ./schema
COPY src/optolink2mqtt/schema/* ./schema/

# do not copy the default configuration file: it's better to error out loudly
# if the user fails to bind-mount his own config file, rather than using a default config file.
# the reason is that at least the MQTT broker IP address is something the user
# will need to configure
RUN mkdir /etc/optolink2mqtt/

# add user optolink2mqtt to image; it joins the "dialout" group (gid 20, like on
# Debian/Raspberry Pi OS hosts) so it can open serial devices passed with --device,
# which keep the host's root:dialout ownership and 0660 mode
RUN if [ "$USERNAME" != "root" ]; then \
    addgroup -S optolink2mqtt && \
    adduser -S ${USERNAME} -G optolink2mqtt && \
    addgroup ${USERNAME} dialout && \
    chown -R ${USERNAME}:optolink2mqtt /opt/optolink2mqtt ; \
    fi

# process run as optolink2mqtt user
USER ${USERNAME}

# set conf path
ENV OPTOLINK2MQTT_CONFIG="/etc/optolink2mqtt/optolink2mqtt.yaml"
ENV OPTOLINK2MQTT_CONFIGSCHEMA="/opt/optolink2mqtt/schema/optolink2mqtt.schema.yaml"

# add deps to PYTHONPATH
ENV PYTHONPATH="/opt/optolink2mqtt/src:/opt/optolink2mqtt/deps"

# run process
# it's important to use python -m to run the module, otherwise the relative imports
# will not work. Remember that the docker image does not contain the actual optolink2mqtt
# wheel installed (this is to make it possible to remove "pip" from the base image in future)
CMD ["python", "-m", "src.main", "run"]
