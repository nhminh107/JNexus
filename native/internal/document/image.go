package document

import (
	"bytes"
	"encoding/base64"
	"errors"
	"image"
	_ "image/jpeg"
	"image/png"
	"os"

	"jnexus/internal/protocol"
)

var documentError = errors.New("document_error")

const imageLimit = 4 << 20

func imageResult(data []byte, meta protocol.Object) (protocol.Object, error) {
	if len(data) > imageLimit || !bytes.HasPrefix(data, []byte("\x89PNG\r\n\x1a\n")) {
		return nil, errors.New("image_limit")
	}
	return protocol.Object{"data": meta, "image": base64.StdEncoding.EncodeToString(data)}, nil
}

func Image(r *protocol.Request, f *os.File) (protocol.Object, error) {
	config, _, err := image.DecodeConfig(f)
	if err != nil {
		return nil, protocol.Unsupported
	}
	w, h := config.Width, config.Height
	if w <= 0 || h <= 0 || w > 32000 || h > 32000 || w*h > 16000000 {
		return nil, errors.New("image_limit")
	}
	crop := r.Args.Crop
	if crop == nil {
		crop = []int{0, 0, w, h}
	}
	if len(crop) != 4 {
		return nil, protocol.Invalid
	}
	x, y, width, height := crop[0], crop[1], crop[2], crop[3]
	if x < 0 || y < 0 || width < 1 || height < 1 || x > w-width || y > h-height {
		return nil, protocol.Invalid
	}
	if _, err = f.Seek(0, 0); err != nil {
		return nil, protocol.ReadError
	}
	src, _, err := image.Decode(f)
	if err != nil {
		return nil, documentError
	}
	scale := max(width, height, 1000)
	dx, dy := max(1, width*1000/scale), max(1, height*1000/scale)
	dst := image.NewNRGBA(image.Rect(0, 0, dx, dy))
	for j := 0; j < dy; j++ {
		for i := 0; i < dx; i++ {
			dst.Set(i, j, src.At(x+i*width/dx, y+j*height/dy))
		}
	}
	var buf bytes.Buffer
	encoder := png.Encoder{CompressionLevel: png.BestSpeed}
	if encoder.Encode(&buf, dst) != nil {
		return nil, documentError
	}
	return imageResult(buf.Bytes(), protocol.Object{"width": w, "height": h, "crop": crop})
}
