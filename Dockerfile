ARG PYTHON_IMAGE=python:3.11.2-slim-bullseye
FROM ${PYTHON_IMAGE}
WORKDIR /opt/stripefoundry
ENV PYTHONDONTWRITEBYTECODE=1
COPY stripefoundry/ stripefoundry/
RUN python -c 'import sys; assert sys.version_info[:3] == (3, 11, 2)' \
    && python -m compileall -q stripefoundry
ENTRYPOINT ["python", "-B", "-m", "stripefoundry"]
CMD ["encode"]
