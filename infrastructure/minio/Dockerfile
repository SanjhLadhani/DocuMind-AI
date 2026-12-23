FROM golang:1.25-alpine AS build
RUN apk add --no-cache git
RUN go install github.com/minio/minio@latest

FROM alpine:3.20
RUN apk add --no-cache ca-certificates curl
COPY --from=build /go/bin/minio /usr/local/bin/minio
EXPOSE 9000 9001
ENTRYPOINT ["minio"]
